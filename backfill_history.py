#!/usr/bin/env python3
"""
backfill_history.py
-------------------
One-off: rebuild the market-based checks (HY spread context, CCC and HYG/LQD)
for every past US trading day the data allows, and write them as one Parquet
file to s3://<bucket>/processed/history/backfill.parquet.

For each past date the downloaded series are cut off at that date and run
through the same eval_hy() / eval_market() code as the daily report, so a
backfilled row is what the monitor would have said that day (with today's
revised data, not the data as first published).

SLOOS, issuance and the composite are left empty: their past values depend on
when each release came out, and the workbook only holds about a year of
monthly issuance.

The first year of FRED's spread history is skipped, because the "percentile
of 3 years" needs a reasonable window behind it (FRED only publishes about 3
years of these ICE BofA series).

Usage (Git Bash, project folder, venv active, after `aws login`):
    python backfill_history.py --dry-run
    python backfill_history.py --bucket credit-monitor-426919304451
"""
import argparse
import os
from collections import Counter

import pandas as pd

import credit_warning_monitor as m
import history

MIN_HISTORY_DAYS = 365


def upto(s, day):
    """Series cut off at `day` (or the fetch error, passed through)."""
    return s if isinstance(s, Exception) else s[s.index <= day]


def backfill_rows(data: dict) -> list[dict]:
    spread = data["spread"]
    first = spread.index[0] + pd.Timedelta(days=MIN_HISTORY_DAYS)
    run_date = m.today()
    rows = []
    for day in spread.index[spread.index >= first]:
        sp = spread[spread.index <= day]
        hy = m.eval_hy(None, sp, "backfill: issuance not rebuilt")
        market = m.eval_market(sp, upto(data["ccc"], day), upto(data["hyg"], day), upto(data["lqd"], day))
        rows.append(history.make_row(hy, market, run_date, "backfill"))
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bucket", default=os.environ.get(m.ENV_S3_BUCKET))
    ap.add_argument("--dry-run", action="store_true", help="compute and summarise, upload nothing")
    args = ap.parse_args()
    if not args.dry_run and not args.bucket:
        ap.error("give --bucket (or set MONITOR_S3_BUCKET), or use --dry-run")

    print("downloading series...")
    data = m.fetch_market_data()
    for name in ("ccc", "hyg", "lqd"):
        if isinstance(data[name], Exception):
            print(f"   warning: {name} not available ({data[name]}); its columns stay empty")

    rows = backfill_rows(data)
    print(f"{len(rows)} rows, {rows[0]['market_date']} to {rows[-1]['market_date']}")
    for col in ("ccc_status", "hyg_lqd_status", "cross_checks_status"):
        print(f"   {col:<20} {dict(Counter(r[col] for r in rows))}")
    size = len(history.to_parquet(rows))
    print(f"   Parquet size: {size / 1024:.0f} KB")

    if args.dry_run:
        print("dry run: nothing uploaded")
        return
    key = history.upload(args.bucket, history.BACKFILL_KEY, rows)
    print(f"uploaded: s3://{args.bucket}/{key}")


if __name__ == "__main__":
    main()
