"""
Offline tests for the email rules in alerts.py. AWS (S3, SNS) is faked.
"""
import io
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import alerts  # noqa: E402
import credit_warning_monitor as m  # noqa: E402
import history  # noqa: E402

G, A, R = "GREEN", "AMBER", "RED"


# ---------------------------------------------------------------------------
# The rule for one leg
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("previous, current, expected", [
    ([G, G, G], A, None),                         # day 1 of AMBER: wait
    ([G, G, A], A, None),                         # day 2: wait
    ([G, A, A], A, (G, A, "held for 3 runs")),    # day 3: email
    ([A, A, A], A, None),                         # still AMBER: no repeat
    ([G, A, G], G, None),                         # a flicker that came back
    ([G, G, A], R, (A, R, "RED moves are reported at once")),
    ([A, A, R], A, (R, A, "RED moves are reported at once")),
    ([R, A, A], A, None),                         # leaving RED was already emailed
    ([A, A, A], G, None),                         # recovery must also hold 3 runs
    ([A, G, G], G, (A, G, "held for 3 runs")),
    ([None, None, None], A, None),                # no history for this leg yet
    ([G, G, "UNKNOWN"], R, None),                 # unknown yesterday: no claim of a change
    ([], R, None),
])
def test_leg_rule(previous, current, expected):
    assert alerts.leg_change(previous, current) == expected


def _row(day, sloos=G, iss=G, cross=G):
    return {"market_date": day, "sloos_status": sloos, "issuance_status": iss, "cross_checks_status": cross}


def test_backfilled_rows_cannot_trigger_lending_or_issuance_alerts():
    d = date(2026, 12, 14)
    prev = [_row(d + timedelta(i), sloos=None, iss=None, cross=A) for i in range(3)]
    assert alerts.find_alerts(prev, _row(d + timedelta(3), sloos=A, iss=A, cross=A)) == [
        ("both-legs", "Bank lending standards AND high-yield issuance are both flashing: the combination that matters")]


def test_both_legs_emails_only_on_the_first_day():
    d = date(2026, 12, 14)
    prev = [_row(d, sloos=A, iss=A), _row(d + timedelta(1), sloos=A, iss=A)]
    assert all(a != "both-legs" for a, _ in alerts.find_alerts(prev, _row(d + timedelta(2), sloos=A, iss=A)))


def test_cross_check_history_from_backfill_ends_the_current_episode_noise():
    # the Dec 2026 situation: cross-checks AMBER for months -> no email when the daily runs start
    d = date(2026, 12, 14)
    prev = [_row(d + timedelta(i), sloos=None, iss=None, cross=A) for i in range(3)]
    assert alerts.find_alerts(prev, _row(d + timedelta(3), cross=A)) == []


# ---------------------------------------------------------------------------
# Sending: SNS, once per market date, weekly summary on Fridays
# ---------------------------------------------------------------------------
class NotFound(Exception):
    def __init__(self):
        self.response = {"Error": {"Code": "404"}}


class FakeS3:
    class exceptions:
        ClientError = NotFound

    def __init__(self, objects):
        self.objects = dict(objects)

    def get_paginator(self, name):
        objects = self.objects

        class P:
            def paginate(self, Bucket, Prefix):
                yield {"Contents": [{"Key": k} for k in sorted(objects) if k.startswith(Prefix)]}
        return P()

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self.objects[Key])}

    def head_object(self, Bucket, Key):
        if Key not in self.objects:
            raise NotFound()

    def put_object(self, Bucket, Key, Body, ContentType):
        self.objects[Key] = Body


class FakeSNS:
    def __init__(self):
        self.sent = []

    def publish(self, TopicArn, Subject, Message):
        assert len(Subject) <= 100 and Subject.isascii() and "\n" not in Subject
        self.sent.append((Subject, Message))


def _full_row(day, cross):
    r = {name: None for name in history.SCHEMA.names}
    r.update(market_date=day, run_date=day + timedelta(1), source="daily_run", composite=cross,
             sloos_status=G, issuance_status=G, cross_checks_status=cross,
             hy_oas_pct=3.5, hy_oas_pctl_3y=0.5, hy_oas_chg_1m_bp=0.0, hy_spread_benign=True)
    return r


def _res(composite, day):
    return {"date": day, "composite": composite,
            "sloos": {"overall": G}, "hy": {"overall": G, "issuance": {"reason": "both normal"}},
            "market": {"overall": composite, "ccc": {"status": composite, "reason": "level 13.7%"},
                       "ratio": {"status": G, "driver": ""}}}


@pytest.fixture
def aws(monkeypatch):
    d0 = date(2026, 12, 14)                       # a Monday
    objects = {history.daily_key(_full_row(d0 + timedelta(i), G)):
               history.to_parquet([_full_row(d0 + timedelta(i), c)])
               for i, c in enumerate([G, A, A])}  # Mon G, Tue A, Wed A
    s3, sns = FakeS3(objects), FakeSNS()

    class FakeBoto3:
        @staticmethod
        def client(name):
            return {"s3": s3, "sns": sns}[name]

    monkeypatch.setitem(sys.modules, "boto3", FakeBoto3)
    monkeypatch.setenv(alerts.ENV_TOPIC, "arn:aws:sns:eu-west-1:123:topic")
    monkeypatch.setenv(alerts.ENV_REPORT_URL, "https://example.cloudfront.net/")
    return s3, sns, d0


def test_confirmed_change_is_emailed_once(aws, monkeypatch):
    s3, sns, d0 = aws
    monkeypatch.setattr(m, "today", lambda: date(2026, 12, 18))   # Friday, but not a scheduled run
    thursday = _full_row(d0 + timedelta(3), A)                     # third AMBER in a row
    sent = alerts.process("b", thursday, _res(A, "2026-12-18"), scheduled=False)
    assert sent == ["Credit monitor: Credit cross-checks: GREEN -> AMBER (2026-12-17)"]
    subject, message = sns.sent[0]
    assert "held for 3 runs" in message and "https://example.cloudfront.net/" in message
    # a second run for the same market date (e.g. a SIFMA upload) sends nothing new
    assert alerts.process("b", thursday, _res(A, "2026-12-18"), scheduled=False) == []
    assert len(sns.sent) == 1


def test_weekly_summary_only_on_scheduled_friday_runs(aws, monkeypatch):
    s3, sns, d0 = aws
    wednesday_again = _full_row(d0 + timedelta(2), A)   # no change to report
    monkeypatch.setattr(m, "today", lambda: date(2026, 12, 17))   # Thursday
    assert alerts.process("b", wednesday_again, _res(A, "2026-12-17"), scheduled=True) == []
    monkeypatch.setattr(m, "today", lambda: date(2026, 12, 18))   # Friday
    sent = alerts.process("b", wednesday_again, _res(A, "2026-12-18"), scheduled=True)
    assert sent == ["Credit monitor weekly summary: AMBER (week to 2026-12-18)"]


def test_test_email_is_labelled_and_always_sent(aws):
    s3, sns, d0 = aws
    subject = alerts.send_test(_full_row(d0, G), _res(G, "2026-12-19"))
    assert subject == "[TEST] Credit monitor email check (2026-12-19)"
    assert sns.sent[0][1].startswith("This is a test email")
    assert "https://example.cloudfront.net/" in sns.sent[0][1]


def test_without_a_topic_nothing_is_sent_or_recorded(aws, monkeypatch):
    s3, sns, d0 = aws
    monkeypatch.delenv(alerts.ENV_TOPIC)
    monkeypatch.setattr(m, "today", lambda: date(2026, 12, 18))
    before = set(s3.objects)
    assert alerts.process("b", _full_row(d0 + timedelta(3), A), _res(A, "2026-12-18"), scheduled=False)
    assert sns.sent == [] and set(s3.objects) == before
