"""
alerts.py
---------
Decides whether a run deserves an email, and sends it through Amazon SNS.

Rules (chosen after querying the backfilled history in Athena: 8 of 13 past
CCC warning episodes lasted three trading days or fewer):
  * RED moves are immediate: a leg turning RED, or leaving RED, emails at once.
  * GREEN <-> AMBER moves must hold for 3 consecutive runs before they email,
    so one- and two-day flickers stay on the report and out of the inbox.
  * The "both legs" combination (bank lending standards AND issuance not
    GREEN) emails the first day it appears.
  * Every Friday, the scheduled run sends a weekly summary, so a silent week
    still proves the monitor is running.

Each email sent is recorded under processed/alerts/<market date>/, so a second
run for the same market date (e.g. a SIFMA upload after the evening run)
never sends the same email twice.

Previous runs are read back from the Parquet history (history.py).
"""
import io
import os

import credit_warning_monitor as m
import history

ENV_TOPIC = "ALERT_TOPIC_ARN"
ENV_REPORT_URL = "REPORT_URL"
ALERTS_PREFIX = "processed/alerts/"
CONFIRM_RUNS = 3
KNOWN = ("GREEN", "AMBER", "RED")
LEGS = {
    "sloos_status": "Bank lending standards",
    "issuance_status": "High-yield issuance",
    "cross_checks_status": "Credit cross-checks",
}


# ----------------------------------------------------------------------------
# Rules (pure functions: no AWS, easy to test)
# ----------------------------------------------------------------------------
def leg_change(previous: list, current) -> tuple | None:
    """previous: this leg's colours on earlier runs, oldest first. Returns
    (from, to, why) if the change should be emailed today, else None.
    Anything that isn't GREEN/AMBER/RED (missing, UNKNOWN) counts as unknown,
    and an unknown neighbour never triggers an email."""
    s = [c if c in KNOWN else None for c in list(previous) + [current]]
    if len(s) < 2 or s[-1] is None or s[-2] is None:
        return None
    cur, prev = s[-1], s[-2]
    if cur != prev and "RED" in (cur, prev):
        return prev, cur, "RED moves are reported at once"
    if len(s) >= CONFIRM_RUNS + 1:
        held, before = s[-CONFIRM_RUNS:], s[-CONFIRM_RUNS - 1]
        if all(c == cur for c in held) and before not in (cur, None, "RED"):
            return before, cur, f"held for {CONFIRM_RUNS} runs"
    return None


def both_legs(row: dict) -> bool:
    """The combination the monitor treats as the key warning."""
    return row.get("sloos_status") in ("AMBER", "RED") and row.get("issuance_status") in ("AMBER", "RED")


def find_alerts(previous_rows: list[dict], row: dict) -> list[tuple[str, str]]:
    """Returns [(alert id, one-line description)] for today's row."""
    out = []
    for col, name in LEGS.items():
        change = leg_change([r.get(col) for r in previous_rows], row.get(col))
        if change:
            old, new, why = change
            out.append((f"{col}-{new}", f"{name}: {old} -> {new} ({why})"))
    if both_legs(row) and not (previous_rows and both_legs(previous_rows[-1])):
        out.append(("both-legs", "Bank lending standards AND high-yield issuance are both flashing: "
                                 "the combination that matters"))
    return out


# ----------------------------------------------------------------------------
# Email text
# ----------------------------------------------------------------------------
def state_lines(res: dict) -> list[str]:
    hy, mk = res["hy"], res["market"]
    lines = [f"Composite: {res['composite']}",
             f"Bank lending standards: {res['sloos']['overall']}"]
    iss = hy.get("issuance", {})
    lines.append(f"High-yield issuance: {hy['overall']}"
                 + (f" - {iss['reason']}" if iss.get("reason") else f" - {iss.get('error', '')}"))
    parts = []
    if mk.get("ccc", {}).get("reason"):
        parts.append(f"CCC {mk['ccc']['status']}: {mk['ccc']['reason']}")
    if mk.get("ratio", {}).get("status"):
        parts.append(f"HYG/LQD {mk['ratio']['status']}" + (f": {mk['ratio']['driver']}" if mk["ratio"].get("driver") else ""))
    lines.append(f"Credit cross-checks: {mk['overall']}" + (" - " + "; ".join(parts) if parts else ""))
    return lines


def compose(kind: str, items: list[str], row: dict, res: dict, report_url: str | None) -> tuple[str, str]:
    day = row["market_date"].isoformat()
    if kind == "weekly":
        subject = f"Credit monitor weekly summary: {res['composite']} (week to {res['date']})"
        head = [f"Weekly summary, latest market date {day}."]
    else:
        first = items[0].split(" (")[0]
        subject = (f"Credit monitor: {first} ({day})" if len(items) == 1
                   else f"Credit monitor: {len(items)} changes, composite {res['composite']} ({day})")
        head = [f"Credit warning monitor, market date {day} (run {res['date']}).", "", "What changed:"]
        head += [f"  - {i}" for i in items]
    body = head + ["", "Current state:"] + [f"  {line}" for line in state_lines(res)]
    if report_url:
        body += ["", f"Full report: {report_url}"]
    # SNS subjects: ASCII only, no line breaks, max 100 characters
    subject = subject.encode("ascii", "replace").decode()[:100]
    return subject, "\n".join(body)


# ----------------------------------------------------------------------------
# AWS side
# ----------------------------------------------------------------------------
def previous_rows(bucket: str, market_date, n: int = CONFIRM_RUNS) -> list[dict]:
    """The last n rows before market_date, oldest first. Daily-run rows win
    over backfilled ones, as in the daily_signals view."""
    import boto3
    import pyarrow.parquet as pq
    s3 = boto3.client("s3")
    keys = []
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=history.HISTORY_PREFIX):
        keys += [o["Key"] for o in page.get("Contents", []) if o["Key"].endswith(".parquet")]
    daily = sorted(k for k in keys if k.startswith(history.HISTORY_PREFIX + "daily-"))
    daily = [k for k in daily if k < history.HISTORY_PREFIX + f"daily-{market_date.isoformat()}"][-n:]
    by_date = {}
    for key in ([history.BACKFILL_KEY] if history.BACKFILL_KEY in keys else []) + daily:   # daily last, so it wins
        body = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
        for r in pq.read_table(io.BytesIO(body)).to_pylist():
            if r["market_date"] < market_date:
                by_date[r["market_date"]] = r
    return [by_date[d] for d in sorted(by_date)][-n:]


def send_test(row: dict, res: dict) -> str | None:
    """A clearly labelled test email, to prove the SNS subscription works.
    Triggered by invoking the function with {"source": "test-email"}."""
    import boto3
    topic = os.environ.get(ENV_TOPIC)
    subject, message = compose("weekly", [], row, res, os.environ.get(ENV_REPORT_URL))
    subject = f"[TEST] Credit monitor email check ({res['date']})"
    message = "This is a test email, sent on request. No alert rule fired.\n\n" + message
    if not topic:
        print(f"would email (no topic set): {subject}")
        return None
    boto3.client("sns").publish(TopicArn=topic, Subject=subject, Message=message)
    print(f"emailed: {subject}")
    return subject


def _already_sent(s3, bucket: str, key: str) -> bool:
    try:
        s3.head_object(Bucket=bucket, Key=key)
        return True
    except s3.exceptions.ClientError as e:
        if e.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
            return False
        raise


def process(bucket: str, row: dict, res: dict, scheduled: bool) -> list[str]:
    """Work out and send today's emails. Returns the subjects sent (or, with
    no SNS topic configured, the subjects that would have been sent)."""
    import boto3
    topic = os.environ.get(ENV_TOPIC)
    report_url = os.environ.get(ENV_REPORT_URL)
    emails = []
    found = find_alerts(previous_rows(bucket, row["market_date"]), row)
    if found:
        emails.append(("change-" + "+".join(a for a, _ in found), *compose("change", [d for _, d in found], row, res, report_url)))
    if scheduled and m.today().weekday() == 4:          # Friday
        emails.append(("weekly", *compose("weekly", [], row, res, report_url)))

    s3, sent = boto3.client("s3"), []
    for alert_id, subject, message in emails:
        marker = f"{ALERTS_PREFIX}{row['market_date'].isoformat()}/{alert_id}.txt"
        if _already_sent(s3, bucket, marker):
            print(f"alert already sent for this market date: {subject}")
            continue
        if topic:
            boto3.client("sns").publish(TopicArn=topic, Subject=subject, Message=message)
            s3.put_object(Bucket=bucket, Key=marker, Body=message.encode("utf-8"), ContentType="text/plain")
        print(f"{'emailed' if topic else 'would email (no topic set)'}: {subject}")
        sent.append(subject)
    return sent
