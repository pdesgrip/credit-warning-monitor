"""
Offline tests for lambda_handler.py -- no network, no AWS. Small fakes stand
in for boto3 (Parameter Store and S3) and for the market-data download.
"""
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import credit_warning_monitor as m  # noqa: E402
import lambda_handler as h  # noqa: E402

BUCKET = "test-bucket"
PARAM = "/credit-monitor/fred-api-key"


class FakeSSM:
    def __init__(self):
        self.calls = 0

    def get_parameter(self, Name, WithDecryption):
        self.calls += 1
        assert Name == PARAM and WithDecryption is True
        return {"Parameter": {"Value": "key-from-parameter-store"}}


class FakeS3:
    def __init__(self, objects):
        self.objects, self.downloaded, self.puts = objects, [], []

    def get_paginator(self, name):
        assert name == "list_objects_v2"
        objects = self.objects

        class Paginator:
            def paginate(self, Bucket, Prefix):
                assert Bucket == BUCKET and Prefix == "raw/sifma/"
                yield {"Contents": [o for o in objects if o["Key"].startswith(Prefix)]}
        return Paginator()

    def download_file(self, bucket, key, path):
        self.downloaded.append(key)
        Path(path).write_bytes(b"workbook bytes")

    def put_object(self, **kw):
        self.puts.append(kw)


def _daily(values, end="2026-12-10"):
    return pd.Series(values, index=pd.bdate_range(end=end, periods=len(values)), dtype=float)


def _market_data():
    q = pd.date_range("2014-01-01", periods=52, freq="QS")
    return {
        "sloos": {sid: pd.Series(np.full(52, 2.0), index=q) for sid in m.SLOOS_SERIES},
        "spread": _daily(np.full(800, 3.5)),
        "ccc": _daily(np.full(800, 9.0)),
        "hyg": _daily(np.full(300, 80.0)),
        "lqd": _daily(np.full(300, 105.0)),
    }


@pytest.fixture
def aws(monkeypatch, tmp_path):
    """Fake AWS: one SSM client and one S3 client shared by the test."""
    ssm, s3 = FakeSSM(), FakeS3([])

    class FakeBoto3:
        @staticmethod
        def client(name):
            return {"ssm": ssm, "s3": s3}[name]

    monkeypatch.setitem(sys.modules, "boto3", FakeBoto3)
    monkeypatch.setattr(h, "TMP_DIR", str(tmp_path))
    monkeypatch.setattr(h, "_fred_key", None)
    monkeypatch.setenv(m.ENV_S3_BUCKET, BUCKET)
    monkeypatch.setenv(h.ENV_KEY_PARAM, PARAM)
    # the handler writes the key into os.environ; make sure that is undone
    monkeypatch.setenv(m.ENV_FRED_KEY, "placeholder")
    monkeypatch.delenv(m.ENV_FRED_KEY)
    monkeypatch.setattr(m, "fetch_market_data", _market_data)
    monkeypatch.setattr(h.alerts, "process", lambda *a, **k: [])   # tested in test_alerts.py
    return ssm, s3


def test_handler_uses_newest_workbook_and_writes_report(aws, monkeypatch):
    ssm, s3 = aws
    old = datetime(2026, 11, 4, 9, 0, tzinfo=timezone.utc)
    new = datetime(2026, 12, 5, 9, 0, tzinfo=timezone.utc)
    s3.objects = [
        {"Key": "raw/sifma/US-Corporate-Bonds-Statistics-SIFMA-nov.xlsx", "LastModified": old},
        {"Key": "raw/sifma/US-Corporate-Bonds-Statistics-SIFMA-dec.xlsx", "LastModified": new},
        {"Key": "raw/sifma/readme.txt", "LastModified": new},
    ]
    seen = {}

    def fake_load(hy_csv, sifma_file):
        seen["path"], seen["mtime"] = sifma_file, Path(sifma_file).stat().st_mtime
        return pd.Series([30.0] * 24, index=pd.date_range(end="2026-11-01", periods=24, freq="MS")), None
    monkeypatch.setattr(m, "load_issuance", fake_load)

    out = h.handler({}, None)

    assert s3.downloaded == ["raw/sifma/US-Corporate-Bonds-Statistics-SIFMA-dec.xlsx"]
    assert seen["path"].endswith("SIFMA-dec.xlsx")
    assert seen["mtime"] == pytest.approx(new.timestamp())     # file dated by its upload
    assert ssm.calls == 1
    assert out["composite"] == "GREEN"
    assert out["uploaded"][0] == f"reports/{out['date']}.html"
    assert {p["Key"] for p in s3.puts} == set(out["uploaded"])
    assert all(p["Bucket"] == BUCKET for p in s3.puts)


def test_missing_workbook_is_reported_and_the_rest_still_runs(aws):
    ssm, s3 = aws
    out = h.handler({}, None)
    assert s3.downloaded == []
    assert out["legs"]["hy"] == "UNKNOWN"
    page = next(p["Body"].decode("utf-8") for p in s3.puts if p["Key"] == "reports/latest.html")
    assert f"no SIFMA workbook in s3://{BUCKET}/raw/sifma/" in page


def test_fred_key_is_read_once_per_warm_container(aws):
    ssm, _ = aws
    h.load_fred_key()
    h.load_fred_key()
    assert ssm.calls == 1
    import os
    assert os.environ[m.ENV_FRED_KEY] == "key-from-parameter-store"


def test_no_parameter_name_means_keyless_fred(aws, monkeypatch):
    ssm, _ = aws
    monkeypatch.delenv(h.ENV_KEY_PARAM)
    h.load_fred_key()
    import os
    assert ssm.calls == 0
    assert m.ENV_FRED_KEY not in os.environ


def test_log_says_what_triggered_the_run():
    upload = {"Records": [{"eventSource": "aws:s3",
                           "s3": {"bucket": {"name": BUCKET},
                                  "object": {"key": "raw/sifma/US-Corporate-Bonds-Statistics-SIFMA.xlsx"}}}]}
    assert h.describe_trigger(upload) == f"upload of s3://{BUCKET}/raw/sifma/US-Corporate-Bonds-Statistics-SIFMA.xlsx"
    assert h.describe_trigger({"source": "schedule"}) == "weekday schedule"
    assert h.describe_trigger({"source": "test-email"}) == "manual run with a test email"
    assert h.describe_trigger({}) == "manual run"
