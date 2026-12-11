"""
Offline tests for data freshness:
  * the SIFMA release date is read from inside the workbook, so an old
    workbook re-downloaded or re-uploaded today is still recognised as old
  * today's ETF price row is ignored while the US session is still open
"""
import re
import sys
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import credit_warning_monitor as m  # noqa: E402

NY = ZoneInfo("America/New_York")


@pytest.fixture(autouse=True)
def no_cloud_settings(monkeypatch):
    monkeypatch.delenv(m.ENV_FRED_KEY, raising=False)
    monkeypatch.delenv(m.ENV_S3_BUCKET, raising=False)


def make_workbook(path, last_updated=None):
    """SIFMA-shaped workbook; adds the Table of Contents sheet when
    last_updated is given (real SIFMA files have it, older test ones don't)."""
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "Issuance"
    ws.append(["Units:", "$ Billion"])
    ws.append([None, "Investment Grade", "High Yield", "Total"])
    for q in ("1Q25", "2Q25", "3Q25", "4Q25", "1Q26", "2Q26", "3Q26"):
        ws.append([q, 400.0, 90.0, 490.0])
    for d in pd.date_range("2025-10-31", periods=13, freq="ME"):
        ws.append([d.to_pydatetime(), 150.0, 30.0, 180.0])
    if last_updated is not None:
        toc = wb.create_sheet("Table of Contents", 0)
        toc.append([None, "US Corporate Bonds: Issuance, Trading Volume, Outstanding"])
        toc.append([None, "Last Updated:", last_updated])
        toc.append([None, "Tab", "Description", "Frequency", "Last Period", "Updated"])
    wb.save(path)
    return str(path)


# ---------------------------------------------------------------------------
# SIFMA release date
# ---------------------------------------------------------------------------
def test_release_date_is_read_from_the_workbook(tmp_path):
    path = make_workbook(tmp_path / "s.xlsx", datetime(2026, 11, 2))
    assert m.hy_issuance_from_sifma_file(path)["published"] == date(2026, 11, 2)


def test_workbook_without_contents_sheet_has_no_release_date(tmp_path):
    path = make_workbook(tmp_path / "s.xlsx")
    assert m.hy_issuance_from_sifma_file(path)["published"] is None


def _report(monkeypatch, tmp_path, sifma_path, on_day):
    monkeypatch.setattr(m, "today", lambda: on_day)
    q = pd.date_range("2014-01-01", periods=52, freq="QS")
    flat = pd.Series(np.full(800, 3.5), index=pd.bdate_range(end="2026-12-10", periods=800))
    monkeypatch.setattr(m, "fred", lambda sid: pd.Series(np.full(52, 2.0), index=q) if sid.startswith("DRT") else flat)
    monkeypatch.setattr(m, "stooq", lambda sym: flat.tail(300) * 20)
    out = tmp_path / "report.html"
    monkeypatch.setattr(sys, "argv", ["x", "--sifma-file", sifma_path, "--html", str(out)])
    m.main()
    return re.sub(r"<[^>]+>", " ", out.read_text(encoding="utf-8"))


def test_old_release_is_flagged_even_if_the_file_is_new(monkeypatch, tmp_path):
    # the December 2026 case: November's workbook, freshly downloaded
    path = make_workbook(tmp_path / "s.xlsx", datetime(2026, 11, 2))
    text = _report(monkeypatch, tmp_path, path, date(2026, 12, 11))
    assert "SIFMA workbook published 2026-11-02 (39 days ago)" in text
    assert "a newer release is probably out" in text


def test_current_release_is_not_flagged(monkeypatch, tmp_path):
    path = make_workbook(tmp_path / "s.xlsx", datetime(2026, 12, 1))
    text = _report(monkeypatch, tmp_path, path, date(2026, 12, 11))
    assert "SIFMA workbook published 2026-12-01 (10 days ago)" in text
    assert "newer release" not in text


# ---------------------------------------------------------------------------
# Unfinished US session
# ---------------------------------------------------------------------------
def _prices(last_day):
    return pd.Series([80.0, 80.5, 81.0], index=pd.bdate_range(end=last_day, periods=3))


@pytest.mark.parametrize("ny_time, rows_kept", [
    (datetime(2026, 12, 11, 14, 0, tzinfo=NY), 2),    # mid-session: today's row dropped
    (datetime(2026, 12, 11, 16, 45, tzinfo=NY), 3),   # after the close: kept
])
def test_todays_price_only_counts_after_the_close(monkeypatch, ny_time, rows_kept):
    monkeypatch.setattr(m, "_now_new_york", lambda: ny_time)
    assert len(m.drop_unfinished_session(_prices("2026-12-11"))) == rows_kept


def test_earlier_days_are_never_dropped(monkeypatch):
    monkeypatch.setattr(m, "_now_new_york", lambda: datetime(2026, 12, 11, 10, 0, tzinfo=NY))
    assert len(m.drop_unfinished_session(_prices("2026-12-10"))) == 3
