"""
Offline tests for the Parquet history (history.py) and the backfill
(backfill_history.py). No network, no AWS.
"""
import io
import sys
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import backfill_history as bf  # noqa: E402
import credit_warning_monitor as m  # noqa: E402
import history  # noqa: E402


def _daily(values, end="2026-12-16"):
    return pd.Series(values, index=pd.bdate_range(end=end, periods=len(values)), dtype=float)


def _market_data(n=780):
    q = pd.date_range("2014-01-01", periods=52, freq="QS")
    # CCC calm, then a sharp widening over the last 20 trading days
    ccc = np.r_[np.full(n - 20, 9.0), np.linspace(9.0, 11.5, 20)]
    return {
        "sloos": {sid: pd.Series(np.full(52, 2.0), index=q) for sid in m.SLOOS_SERIES},
        "spread": _daily(np.full(n, 3.5)),
        "ccc": _daily(ccc),
        "hyg": _daily(np.full(n, 80.0)),
        "lqd": RuntimeError("price source down"),
    }


def _read(blob):
    return pq.read_table(io.BytesIO(blob))


def test_daily_row_matches_the_table_schema():
    data = _market_data()
    data["issuance"] = pd.Series([30.0] * 24, index=pd.date_range(end="2026-11-01", periods=24, freq="MS"))
    data["load_error"] = None
    res = m.compute(data)
    row = history.make_row(res["hy"], res["market"], date(2026, 12, 17), "daily_run",
                           sloos=res["sloos"], composite=res["composite"])
    table = _read(history.to_parquet([row]))
    assert table.schema.equals(history.SCHEMA)
    got = table.to_pylist()[0]
    assert got["market_date"] == date(2026, 12, 16)          # the US day described, not the run day
    assert got["sloos_ci_large_pct"] == 2.0
    assert got["issuance_status"] == "GREEN"
    assert got["hyg_lqd_status"] is None                     # failed source -> empty, not an error
    assert history.daily_key(row) == "processed/history/daily-2026-12-16.parquet"


def test_backfill_skips_the_first_year_and_leaves_other_legs_empty():
    rows = bf.backfill_rows(_market_data())
    first_data_day = _market_data()["spread"].index[0]
    assert rows[0]["market_date"] >= (first_data_day + pd.Timedelta(days=365)).date()
    assert rows[-1]["market_date"] == date(2026, 12, 16)
    assert {r["source"] for r in rows} == {"backfill"}
    assert all(r["composite"] is None and r["sloos_status"] is None and r["issuance_status"] is None for r in rows)
    assert _read(history.to_parquet(rows)).num_rows == len(rows)


def test_backfill_has_no_lookahead():
    # each date only sees data up to that date: the late CCC spike must not
    # colour the rows from before it started
    rows = {r["market_date"]: r for r in bf.backfill_rows(_market_data())}
    assert rows[date(2026, 11, 2)]["ccc_status"] == "GREEN"
    assert rows[date(2026, 12, 16)]["ccc_status"] == "RED"
