"""
history.py
----------
One row per market date, stored as Parquet under s3://<bucket>/processed/history/
and queried with Amazon Athena (see sql/).

  * The daily Lambda run writes  processed/history/daily-<date>.parquet
  * backfill_history.py writes   processed/history/backfill.parquet

<date> is the market date: the as-of date of the HY spread, i.e. the US
trading day the numbers describe (a run on Tuesday evening describes Monday).
A re-run for the same market date overwrites its file, so there is one daily
file per date. Where a backfilled date also has a daily file, the
daily_signals view in sql/ keeps the daily row.

The data is a few hundred kilobytes, so the table is deliberately not
partitioned: every query reads everything and still scans well under the
10 MB Athena bills as a minimum.
"""
import io
from datetime import date

import pyarrow as pa
import pyarrow.parquet as pq

HISTORY_PREFIX = "processed/history/"

# Explicit column types: every file must match the Athena table exactly, and a
# column that happens to be empty in one file must not be guessed as "null".
SCHEMA = pa.schema([
    ("market_date", pa.date32()),        # US trading day the row describes
    ("run_date", pa.date32()),           # day the row was computed
    ("source", pa.string()),             # 'daily_run' or 'backfill'
    ("composite", pa.string()),          # worst leg; empty for backfill rows
    # bank lending standards (SLOOS), empty for backfill rows
    ("sloos_status", pa.string()),
    ("sloos_ci_large_pct", pa.float64()),
    ("sloos_ci_small_pct", pa.float64()),
    ("sloos_cards_pct", pa.float64()),
    # high-yield issuance (SIFMA), empty for backfill rows
    ("issuance_status", pa.string()),
    ("issuance_as_of", pa.string()),     # YYYY-MM
    ("issuance_ratio", pa.float64()),
    ("issuance_recent_yoy", pa.float64()),
    ("quiet_shutdown", pa.bool_()),
    # HY spread context
    ("hy_oas_pct", pa.float64()),
    ("hy_oas_pctl_3y", pa.float64()),
    ("hy_oas_chg_1m_bp", pa.float64()),
    ("hy_spread_benign", pa.bool_()),
    # credit cross-checks
    ("ccc_oas_pct", pa.float64()),
    ("ccc_pctl_3y", pa.float64()),
    ("ccc_chg_1m_bp", pa.float64()),
    ("ccc_gap_vs_hy_pct", pa.float64()),
    ("ccc_gap_chg_1m_bp", pa.float64()),
    ("ccc_status", pa.string()),
    ("hyg_lqd_chg_1m", pa.float64()),
    ("hyg_chg_1m", pa.float64()),
    ("hyg_lqd_status", pa.string()),
    ("hyg_lqd_driver", pa.string()),
    ("cross_checks_status", pa.string()),
])


def _num(v):
    return None if v is None else float(v)


def make_row(hy: dict, market: dict, run_date: date, source: str,
             sloos: dict | None = None, composite: str | None = None) -> dict:
    """Flatten one run's results into a history row. hy and market are the
    outputs of eval_hy() and eval_market(); sloos is left out for backfills."""
    sp = hy["spread"]
    iss = hy.get("issuance", {})
    iss_ok = "error" not in iss
    ccc = market.get("ccc", {})
    ccc_ok = "error" not in ccc
    rt = market.get("ratio", {})
    rt_ok = "error" not in rt

    sl = {}
    if sloos:
        by_series = {d.get("series"): d for d in sloos["indicators"].values() if "error" not in d}
        sl = {sid: by_series.get(sid, {}).get("net_pct_tightening")
              for sid in ("DRTSCILM", "DRTSCIS", "DRTSCLCC")}

    return {
        "market_date": date.fromisoformat(sp["as_of"]),
        "run_date": run_date,
        "source": source,
        "composite": composite,
        "sloos_status": sloos["overall"] if sloos else None,
        "sloos_ci_large_pct": _num(sl.get("DRTSCILM")),
        "sloos_ci_small_pct": _num(sl.get("DRTSCIS")),
        "sloos_cards_pct": _num(sl.get("DRTSCLCC")),
        "issuance_status": iss.get("status") if iss_ok else None,
        "issuance_as_of": iss.get("as_of") if iss_ok else None,
        "issuance_ratio": _num(iss.get("ratio")) if iss_ok else None,
        "issuance_recent_yoy": _num(iss.get("recent_yoy")) if iss_ok else None,
        "quiet_shutdown": iss.get("quiet_shutdown_flag") if iss_ok else None,
        "hy_oas_pct": _num(sp["oas_pct"]),
        "hy_oas_pctl_3y": _num(sp["pctl_3y"]),
        "hy_oas_chg_1m_bp": _num(sp["chg_1m_bp"]),
        "hy_spread_benign": bool(sp["benign"]),
        "ccc_oas_pct": _num(ccc.get("oas_pct")) if ccc_ok else None,
        "ccc_pctl_3y": _num(ccc.get("pctl_3y")) if ccc_ok else None,
        "ccc_chg_1m_bp": _num(ccc.get("chg_1m_bp")) if ccc_ok else None,
        "ccc_gap_vs_hy_pct": _num(ccc.get("diff_vs_hy_pct")) if ccc_ok else None,
        "ccc_gap_chg_1m_bp": _num(ccc.get("diff_chg_1m_bp")) if ccc_ok else None,
        "ccc_status": ccc.get("status") if ccc_ok else None,
        "hyg_lqd_chg_1m": _num(rt.get("chg_1m")) if rt_ok else None,
        "hyg_chg_1m": _num(rt.get("hyg_chg_1m")) if rt_ok else None,
        "hyg_lqd_status": rt.get("status") if rt_ok else None,
        "hyg_lqd_driver": (rt.get("driver") or None) if rt_ok else None,
        "cross_checks_status": market["overall"],
    }


def to_parquet(rows: list[dict]) -> bytes:
    buf = io.BytesIO()
    pq.write_table(pa.Table.from_pylist(rows, schema=SCHEMA), buf, compression="snappy")
    return buf.getvalue()


def upload(bucket: str, key: str, rows: list[dict]) -> str:
    import boto3
    boto3.client("s3").put_object(Bucket=bucket, Key=key, Body=to_parquet(rows),
                                  ContentType="application/vnd.apache.parquet")
    return key


def daily_key(row: dict) -> str:
    return f"{HISTORY_PREFIX}daily-{row['market_date'].isoformat()}.parquet"


BACKFILL_KEY = f"{HISTORY_PREFIX}backfill.parquet"
