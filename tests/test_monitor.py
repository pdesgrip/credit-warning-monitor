"""
Offline tests -- no network. Run with:  python -m pytest -q

Covers the parts most likely to break silently:
  * the SIFMA workbook parser (mixed annual / YTD / quarterly / monthly rows)
  * the issuance scoring and the "quiet shutdown" flag
  * the CCC / HYG-LQD cross-checks
  * sparkline date-axis formatting
"""
import re
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import credit_warning_monitor as m  # noqa: E402


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def no_cloud_settings(monkeypatch):
    """Tests must never reach AWS or FRED, even when the settings are present
    in the shell that runs them."""
    monkeypatch.delenv(m.ENV_FRED_KEY, raising=False)
    monkeypatch.delenv(m.ENV_S3_BUCKET, raising=False)


@pytest.fixture
def sifma_workbook(tmp_path):
    """Synthetic workbook mimicking SIFMA's 'Issuance' sheet layout:
    metadata rows, a two-row header, then annual / YTD / quarterly / monthly
    rows all sharing the first column. Real SIFMA data is not redistributed."""
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Issuance"
    ws.append(["Security:", "US Corporate Bonds"])
    ws.append(["Units:", "$ Billion"])
    ws.append([None])
    ws.append([None, "Nonconvertible"])
    ws.append([None, "Investment Grade", "High Yield", "Total"])
    for yr in (2023, 2024, 2025):                          # annual -> ignored
        ws.append([yr, 1300.0, 300.0, 1600.0])
    ws.append([None])
    ws.append(["YTD 2025", 1000.0, 200.0, 1200.0])
    ws.append(["YTD 2026", 1100.0, 220.0, 1320.0])
    ws.append([None])
    for q in ("1Q25", "2Q25", "3Q25", "4Q25", "1Q26", "2Q26"):  # quarterly
        ws.append([q, 400.0, 90.0, 490.0])                     # 30/month
    ws.append([None])
    months = pd.date_range("2025-08-31", periods=13, freq="ME")
    vals = [30.0] * 10 + [12.0, 10.0, 8.0]                     # last 3 collapse
    for d, v in zip(months, vals):
        ws.append([d.to_pydatetime(), 150.0, v, 150.0 + v])
    path = tmp_path / "sifma.xlsx"
    wb.save(path)
    return path


def daily(values, end="2026-10-02"):
    idx = pd.bdate_range(end=end, periods=len(values))
    return pd.Series(values, index=idx, dtype=float)


# ---------------------------------------------------------------------------
# SIFMA parser
# ---------------------------------------------------------------------------
def test_parser_reads_each_row_type(sifma_workbook):
    d = m.hy_issuance_from_sifma_file(str(sifma_workbook))
    assert d["ytd"] == {2025: 200.0, 2026: 220.0}
    assert len(d["quarterly"]) == 6
    assert len(d["monthly_raw"]) == 13
    # annual rows must not leak in as bogus dates
    assert d["monthly"].index.min() >= pd.Timestamp("2025-01-01")


def test_parser_prefers_monthly_over_quarterly(sifma_workbook):
    d = m.hy_issuance_from_sifma_file(str(sifma_workbook))
    full = d["monthly"]
    assert full[pd.Timestamp("2026-08-01")] == pytest.approx(8.0)    # real monthly
    assert full[pd.Timestamp("2025-02-01")] == pytest.approx(30.0)   # quarterly / 3
    assert full.index.is_monotonic_increasing


# ---------------------------------------------------------------------------
# Issuance scoring
# ---------------------------------------------------------------------------
def test_quiet_shutdown_fires_when_issuance_collapses_and_spreads_benign(sifma_workbook):
    d = m.hy_issuance_from_sifma_file(str(sifma_workbook))
    spread = daily(np.linspace(4.0, 2.7, 800))          # tightening -> benign
    out = m.eval_hy(d, spread)
    iss = out["issuance"]
    assert iss["ratio"] == pytest.approx(10.0 / 30.0, abs=0.01)
    assert iss["status"] == "RED"
    assert iss["quiet_shutdown_flag"] is True
    assert iss["ytd_yoy"] == pytest.approx(0.10)


def test_short_history_is_unknown_not_green():
    spread = daily(np.full(300, 3.0))
    out = m.eval_hy(pd.Series([30.0] * 5, index=pd.date_range("2026-01-01", periods=5, freq="MS")), spread)
    assert out["overall"] == "UNKNOWN"


# ---------------------------------------------------------------------------
# Cross-checks
# ---------------------------------------------------------------------------
def test_ccc_decompression_turns_red(monkeypatch):
    hy = daily(np.full(800, 3.0))
    ccc_vals = np.r_[np.full(770, 9.0), np.linspace(9.0, 11.0, 30)]   # +200bp
    monkeypatch.setattr(m, "fred", lambda sid: daily(ccc_vals))
    flat = daily(np.full(300, 80.0))
    monkeypatch.setattr(m, "stooq", lambda sym: flat)
    out = m.eval_market(hy)
    assert out["ccc"]["status"] == "RED"
    assert out["ratio"]["status"] == "GREEN"
    assert out["overall"] == "RED"


def test_rates_driven_label(monkeypatch):
    hy = daily(np.full(800, 3.0))
    monkeypatch.setattr(m, "fred", lambda sid: daily(np.full(800, 9.0)))
    falling = np.r_[np.full(270, 80.0), np.linspace(80.0, 76.0, 30)]  # both -5%
    prices = {"hyg.us": daily(falling), "lqd.us": daily(falling * 1.3)}
    monkeypatch.setattr(m, "stooq", lambda sym: prices[sym])
    out = m.eval_market(hy)
    assert out["ratio"]["driver"].startswith("rates-driven")


# ---------------------------------------------------------------------------
# Chart labels
# ---------------------------------------------------------------------------
def _labels(svg):
    return re.findall(r">([^<]+)</text>", svg)[-3:]


def test_long_span_axis_uses_years():
    s = pd.Series(np.arange(49.0), index=pd.date_range("2014-07-01", periods=49, freq="QS"))
    assert _labels(m._svg_line(s)) == ["2014", "2020", "2026"]


def test_short_span_axis_uses_month_and_year():
    s = pd.Series(np.arange(13.0), index=pd.date_range("2025-09-01", periods=13, freq="MS"))
    assert _labels(m._svg_line(s)) == ["Sep '25", "Mar '26", "Sep '26"]


def test_high_ccc_level_is_amber_even_when_widening_slowly(monkeypatch):
    # Nov 2026 case: CCC ~14% at the top of its range, but only +60bp in a month.
    hy = daily(np.r_[np.full(770, 3.3), np.linspace(3.3, 3.72, 30)])
    ccc_vals = np.r_[np.linspace(8.0, 13.45, 770), np.linspace(13.45, 14.05, 30)]
    monkeypatch.setattr(m, "fred", lambda sid: daily(ccc_vals))
    flat = daily(np.full(300, 80.0))
    monkeypatch.setattr(m, "stooq", lambda sym: flat)
    out = m.eval_market(hy)
    assert out["ccc"]["status"] == "AMBER"
    assert out["ccc"]["reason"].startswith("level")


def test_calm_ccc_stays_green(monkeypatch):
    hy = daily(np.full(800, 3.0))
    monkeypatch.setattr(m, "fred", lambda sid: daily(np.r_[np.full(400, 9.0), np.full(400, 7.0)]))
    flat = daily(np.full(300, 80.0))
    monkeypatch.setattr(m, "stooq", lambda sym: flat)
    out = m.eval_market(hy)
    assert out["ccc"]["status"] == "GREEN"


def _monthly(values, end="2026-11-01"):
    return pd.Series(values, index=pd.date_range(end=end, periods=len(values), freq="MS"), dtype=float)


def test_one_big_month_cannot_hide_a_yoy_slump():
    # Nov 2026 shape: steady ~30/month, a Sep spike of 61, then Oct 12.6 / Nov 18
    # against Oct 19.2 / Nov 30 a year earlier. 3m ratio ~1.0, but y/y is -38%.
    vals = [30.0] * 11 + [19.2, 30.0] + [30.0] * 8 + [61.1, 12.6, 18.0]
    spread = daily(np.full(800, 3.5))
    out = m.eval_hy(_monthly(vals), spread)
    iss = out["issuance"]
    assert iss["ratio"] >= 0.9                           # run-rate alone says fine
    assert iss["recent_yoy"] == pytest.approx(30.6 / 49.2 - 1, abs=0.01)
    assert iss["status"] == "AMBER"
    assert "year earlier" in iss["reason"]


def test_healthy_issuance_stays_green():
    out = m.eval_hy(_monthly([30.0] * 24), daily(np.full(800, 3.5)))
    assert out["issuance"]["status"] == "GREEN"
    assert out["issuance"]["recent_yoy"] == pytest.approx(0.0)


def test_missing_sifma_file_is_reported_not_called_short_history(monkeypatch, tmp_path):
    q = pd.date_range("2014-01-01", periods=52, freq="QS")
    sloos = pd.Series(np.full(52, 2.0), index=q)
    def fake_fred(sid):
        return sloos if sid.startswith("DRT") else daily(np.full(800, 3.5))
    monkeypatch.setattr(m, "fred", fake_fred)
    monkeypatch.setattr(m, "stooq", lambda sym: daily(np.full(300, 80.0)))
    out_html = tmp_path / "report.html"
    missing = tmp_path / "US-Corporate-Bonds-Statistics-SIFMA.xlsx"
    monkeypatch.setattr(sys, "argv", ["x", "--sifma-file", str(missing), "--html", str(out_html)])
    m.main()
    page = out_html.read_text(encoding="utf-8")
    assert "issuance data not loaded: file not found" in page   # the card itself
    assert "download it from SIFMA" in page
    assert "SIFMA file not found" in page                       # the footer
    assert "free variable" not in page
    assert "insufficient issuance history" not in page


def test_page_has_no_shorthand(monkeypatch, tmp_path, sifma_workbook):
    q = pd.date_range("2014-01-01", periods=52, freq="QS")
    def fake_fred(sid):
        return pd.Series(np.full(52, 2.0), index=q) if sid.startswith("DRT") else daily(np.full(800, 3.5))
    monkeypatch.setattr(m, "fred", fake_fred)
    monkeypatch.setattr(m, "stooq", lambda sym: daily(np.full(300, 80.0)))
    out_html = tmp_path / "report.html"
    monkeypatch.setattr(sys, "argv", ["x", "--sifma-file", str(sifma_workbook), "--html", str(out_html)])
    m.main()
    text = re.sub(r"<style.*?</style>|<svg.*?</svg>|<[^>]+>", " ", out_html.read_text(encoding="utf-8"), flags=re.S)
    for bad in (" LY", "pctl", " 1m ", " 3m ", "12m", "y/y", "prev "):
        assert bad not in text, f"shorthand {bad!r} on the page"
    assert "Glossary" in text


# ---------------------------------------------------------------------------
# Cloud-readiness: FRED API key, fetch/compute split, S3 upload
# ---------------------------------------------------------------------------
class _Resp:
    def __init__(self, status_code=200, payload=None):
        self.status_code, self._payload = status_code, payload or {}

    def json(self):
        return self._payload


def test_fred_uses_official_api_when_key_is_set(monkeypatch):
    seen = {}
    def fake_get(url, **kw):
        seen["url"], seen["params"] = url, kw["params"]
        return _Resp(payload={"observations": [
            {"date": "2026-11-27", "value": "3.10"},
            {"date": "2026-11-30", "value": "."},          # FRED's "no value" marker
            {"date": "2026-12-01", "value": "3.25"}]})
    monkeypatch.setenv(m.ENV_FRED_KEY, "secret-key")
    monkeypatch.setattr(m.requests, "get", fake_get)
    s = m.fred("BAMLH0A0HYM2")
    assert seen["url"] == m.FRED_API
    assert seen["params"]["series_id"] == "BAMLH0A0HYM2"
    assert list(s.values) == [3.10, 3.25]                  # the gap is dropped
    assert s.index[-1] == pd.Timestamp("2026-12-01")


def test_fred_errors_never_contain_the_api_key(monkeypatch):
    monkeypatch.setenv(m.ENV_FRED_KEY, "secret-key")
    monkeypatch.setattr(m.requests, "get", lambda url, **kw: _Resp(status_code=400))
    with pytest.raises(RuntimeError) as bad_status:
        m.fred("DRTSCILM")
    def boom(url, **kw):
        raise m.requests.ConnectionError("failed: /fred/series/observations?api_key=secret-key")
    monkeypatch.setattr(m.requests, "get", boom)
    with pytest.raises(RuntimeError) as no_network:
        m.fred("DRTSCILM")
    for err in (bad_status, no_network):
        assert "secret-key" not in str(err.value)
        assert "DRTSCILM" in str(err.value)


def test_compute_scores_fetched_data_without_touching_the_network(monkeypatch):
    def no_network(*a, **kw):
        raise AssertionError("compute() must not fetch anything")
    monkeypatch.setattr(m, "fred", no_network)
    monkeypatch.setattr(m, "stooq", no_network)
    q = pd.date_range("2014-01-01", periods=52, freq="QS")
    data = {
        "sloos": {sid: pd.Series(np.full(52, 2.0), index=q) for sid in m.SLOOS_SERIES},
        "spread": daily(np.full(800, 3.5)),
        "ccc": daily(np.full(800, 9.0)),
        "hyg": daily(np.full(300, 80.0)),
        "lqd": RuntimeError("price source down"),       # one failed source...
        "issuance": _monthly([30.0] * 24),
        "load_error": None,
    }
    res = m.compute(data)
    assert res["composite"] == "GREEN"
    assert res["market"]["ratio"] == {"error": "price source down"}   # ...shows on its own card
    assert res["market"]["ccc"]["status"] == "GREEN"                  # and the rest still score
    assert '"composite": "GREEN"' in m.snapshot_json(res)


def test_s3_upload_writes_dated_and_latest_copies(monkeypatch):
    puts = []
    class FakeS3:
        def put_object(self, **kw):
            puts.append(kw)
    class FakeBoto3:
        @staticmethod
        def client(name):
            assert name == "s3"
            return FakeS3()
    monkeypatch.setitem(sys.modules, "boto3", FakeBoto3)
    keys = m.upload_to_s3("my-bucket", "<html>caf\u00e9</html>", "{}", "2026-12-08")
    assert keys == ["reports/2026-12-08.html", "reports/latest.html",
                    "processed/snapshots/2026-12-08.json", "processed/snapshots/latest.json"]
    assert {p["Bucket"] for p in puts} == {"my-bucket"}
    assert puts[0]["ContentType"].startswith("text/html")
    assert puts[0]["Body"] == "<html>caf\u00e9</html>".encode("utf-8")
