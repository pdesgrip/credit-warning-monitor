"""
lambda_handler.py
-----------------
AWS Lambda entry point for the credit warning monitor.

Runs on the weekday schedule (event {"source": "schedule"}), on request with
{"source": "test-email"} to check that alert emails arrive, and whenever a workbook is uploaded to
raw/sifma/ (S3 event notification). Each run:
  1. reads the FRED API key from Systems Manager Parameter Store (once per
     warm container, then cached),
  2. downloads the newest SIFMA workbook from s3://<bucket>/raw/sifma/,
  3. runs the same fetch -> compute -> report steps as a local run,
  4. writes the HTML report and JSON snapshot back to the bucket,
  5. adds the day's row to the Parquet history that Athena queries,
  6. emails through SNS when the rules in alerts.py say so.

Settings (Lambda environment variables):
    MONITOR_S3_BUCKET  the project bucket (required)
    ALERT_TOPIC_ARN    SNS topic for emails (optional; without it alerts are only logged)
    REPORT_URL         public address of the report, put in the emails (optional)
    FRED_KEY_PARAM     Parameter Store name of the FRED API key (optional;
                       without it the keyless FRED CSV endpoint is used)

Everything printed goes to the function's CloudWatch log.
"""
import os
from datetime import date

import alerts
import credit_warning_monitor as m
import history

ENV_KEY_PARAM = "FRED_KEY_PARAM"
SIFMA_PREFIX = "raw/sifma/"
TMP_DIR = "/tmp"          # the only writable folder inside Lambda

_fred_key = None          # cached between runs while the container stays warm


def load_fred_key() -> None:
    """Put the FRED key from Parameter Store into the environment, where
    credit_warning_monitor.fred() looks for it. No-op if no parameter is set."""
    global _fred_key
    name = os.environ.get(ENV_KEY_PARAM)
    if not name:
        return
    if _fred_key is None:
        import boto3
        resp = boto3.client("ssm").get_parameter(Name=name, WithDecryption=True)
        _fred_key = resp["Parameter"]["Value"]
    os.environ[m.ENV_FRED_KEY] = _fred_key


def download_latest_sifma(bucket: str) -> str | None:
    """Copy the most recently uploaded .xlsx under raw/sifma/ to /tmp and
    return its local path, or None if there is no workbook in the bucket.

    The copy's file date is set to the upload time, so the report's
    "N days old" note measures the upload, not this download."""
    import boto3
    s3 = boto3.client("s3")
    newest = None
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=SIFMA_PREFIX):
        for obj in page.get("Contents", []):
            if obj["Key"].lower().endswith((".xlsx", ".xls")):
                if newest is None or obj["LastModified"] > newest["LastModified"]:
                    newest = obj
    if newest is None:
        return None
    path = os.path.join(TMP_DIR, os.path.basename(newest["Key"]))
    s3.download_file(bucket, newest["Key"], path)
    stamp = newest["LastModified"].timestamp()
    os.utime(path, (stamp, stamp))
    print(f"SIFMA workbook: s3://{bucket}/{newest['Key']} (uploaded {newest['LastModified']:%Y-%m-%d})")
    return path


def describe_trigger(event) -> str:
    """One line for the log saying why this run happened."""
    event = event or {}
    if event.get("source") == "schedule":
        return "weekday schedule"
    if event.get("source") == "test-email":
        return "manual run with a test email"
    records = event.get("Records") or []
    if records and records[0].get("eventSource") == "aws:s3":
        return f"upload of s3://{records[0]['s3']['bucket']['name']}/{records[0]['s3']['object']['key']}"
    return "manual run"


def handler(event, context):
    bucket = os.environ[m.ENV_S3_BUCKET]
    print(f"Triggered by: {describe_trigger(event)}")
    load_fred_key()
    print(f"Credit warning monitor  -  {m.today()}  (FRED via {'API key' if os.environ.get(m.ENV_FRED_KEY) else 'public CSV'})\n")

    # FETCH
    sifma_path = download_latest_sifma(bucket)
    if sifma_path:
        issuance, load_error = m.load_issuance(None, sifma_path)
    else:
        issuance, load_error = None, f"issuance data not loaded: no SIFMA workbook in s3://{bucket}/{SIFMA_PREFIX}"
    data = m.fetch_market_data()          # raises if the HY spread can't be fetched -> run fails
    data["issuance"], data["load_error"] = issuance, load_error

    # COMPUTE
    res = m.compute(data)

    # REPORT
    m.print_summary(res, load_error)
    iss_series = issuance["monthly"] if isinstance(issuance, dict) else issuance
    page = m.render_html(res["sloos"], res["hy"], res["market"], res["composite"],
                         data["spread"], iss_series, sifma_path)
    keys = m.upload_to_s3(bucket, page, m.snapshot_json(res), res["date"])

    # HISTORY: one Parquet row per market date, for Athena
    row = history.make_row(res["hy"], res["market"], date.fromisoformat(res["date"]), "daily_run",
                           sloos=res["sloos"], composite=res["composite"])
    keys.append(history.upload(bucket, history.daily_key(row), [row]))
    for key in keys:
        print(f"uploaded: s3://{bucket}/{key}")

    # ALERTS: email on meaningful changes, plus the Friday summary
    sent = alerts.process(bucket, row, res, scheduled=(event or {}).get("source") == "schedule")
    if (event or {}).get("source") == "test-email":
        test = alerts.send_test(row, res)
        sent += [test] if test else []

    return {
        "date": res["date"],
        "composite": res["composite"],
        "legs": {"sloos": res["sloos"]["overall"], "hy": res["hy"]["overall"],
                 "cross_checks": res["market"]["overall"]},
        "uploaded": keys,
        "emails": sent,
    }
