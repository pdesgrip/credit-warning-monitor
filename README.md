# Credit Warning Monitor

A Python tool that watches the **credit signals that tend to lead equity bear markets** (instead of the ones that only confirm them) and turns them into a one-page traffic-light dashboard.

![Dashboard](docs/dashboard.png)

*Live output from October 2026: the composite is RED because CCC spreads went above 1,200bp and decompressed sharply from the broader high-yield index. Lending standards and primary-market issuance stayed healthy, which makes this a "weakest-link" stress reading, not a broad credit turn.*

---

## Why this exists

Popular macro signals such as the yield-curve inversion either lag or have lost reliability since QE. Credit tends to give an earlier warning, in a fairly consistent order:

1. **Banks tighten lending standards.** This shows up in the Fed's Senior Loan Officer Survey (SLOOS) and historically leads high-yield spread widening by several quarters.
2. **The high-yield primary market quietly shuts.** New issuance dries up *before* secondary-market spreads move.
3. **The weakest credits crack first.** CCC spreads widen ahead of the headline index.

Most dashboards only track spreads, which is step 3 at index level. This tool watches all three steps. It also separates **credit-driven** weakness from **rates-driven** weakness, because high-yield ETFs can fall just because Treasury yields rose.

## What it measures

| Leg | Signal | Source | Frequency | AMBER / RED rule |
|---|---|---|---|---|
| **Lending standards** | Net % of banks tightening: C&I (large/mid and small firms) and credit cards | FRED (`DRTSCILM`, `DRTSCIS`, `DRTSCLCC`) | Quarterly | ≥ 20% / ≥ 40%; momentum upgrade on a fast rise from a low base |
| **HY primary market** | 3-month HY issuance run-rate vs prior 12-month average, and the last 2 months vs the same 2 months a year earlier | SIFMA US Corporate Bond Statistics | Monthly | < 70% / < 50% of run-rate, or down ≥ 30% / ≥ 50% year on year; **"quiet shutdown" flag** if issuance collapses while spreads still look benign |
| | HY option-adjusted spread, 3-year percentile | FRED (`BAMLH0A0HYM2`) | Daily | Context for the issuance leg |
| **Cross-checks** | CCC & lower OAS: level, 1-month change, and decompression vs headline HY | FRED (`BAMLH0A3HYC`) | Daily | AMBER if OAS ≥ 10% (distressed) or top decile of 3y, or +75bp / +50bp gap in 1m; RED at +150bp / +100bp gap. The card states which rule set the colour |
| | HYG/LQD ratio: credit vs rates attribution | Stooq, Yahoo fallback | Daily | ≤ −1.5% in 1 month → AMBER (capped, because it is noisy on its own) |

The **composite** is the worst of the three legs. Every threshold is a named constant at the top of the script, so you can tune them.

## Design notes

These are the problems that took the most work:

- **Parsing a messy institutional workbook.** SIFMA's issuance sheet mixes annual totals, YTD rows, quarterly rows (`2Q26`) and monthly datetimes in a single column. A naive date coercion turned integer years into dates and produced a **false RED** (an apparent 50% issuance collapse). The parser now classifies each row type explicitly. It also fills in older months from the quarterly totals, so the 12-month baseline still has data even though SIFMA only publishes ~13 months of monthly figures.
- **One big month can hide a slump.** In late 2026 a record September (~$61bn) kept the 3-month run-rate looking normal while October and November high-yield issuance fell ~35–40% year on year. A second test, the last two months against the same two months a year earlier, catches this, and it compares like with like across seasons, so summer or December lulls don't trigger it.
- **Data revisions are part of the signal.** SIFMA's latest one or two months print soft and are revised up as the underlying data settles. In one release a sharp July–August slump was revised up by about 50%. The latest month is best read with caution.
- **Separating rates from credit.** When HYG falls, the HYG/LQD ratio shows whether high yield is underperforming investment grade (credit risk being repriced) or falling in line with it (duration). The dashboard labels the driver automatically.
- **Mixed data frequencies on one page.** Quarterly, monthly and daily series sit side by side. Each card shows its own as-of date, and chart axes switch between year labels and month labels depending on the time span. Without that, a 12-year quarterly chart can be misread as days within one month.
- **Robust data fetching.** No API keys are needed. FRED's public CSV endpoint supplies the macro series. ETF prices come from Stooq, with a browser user agent (Stooq rejects bare scripts), a mirror, and a Yahoo fallback.

## Setup

Requires Python 3.10+.

**Windows (Git Bash)**
```bash
git clone https://github.com/pdesgrip/credit-warning-monitor.git
cd credit-warning-monitor
python -m venv .venv
```
```bash
source .venv/Scripts/activate
python -m pip install -r requirements.txt
```

**macOS / Linux**
```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

### Getting the issuance data

SIFMA's download is behind a free registration form, so the workbook is fetched by hand and is **not included in this repo**:

1. Go to [SIFMA → US Corporate Bonds Statistics](https://www.sifma.org/research/statistics/us-corporate-bonds-statistics) and click **Download**.
2. Choose **US Corporate Bond Statistics**.
3. Save the `.xlsx` into the project folder.

SIFMA updates it in the first week of each month. Without it, the issuance leg reports `UNKNOWN` and the other legs still run.

## Usage

```bash
# Terminal summary
python credit_warning_monitor.py --sifma-file US-Corporate-Bonds-Statistics-SIFMA.xlsx

# HTML dashboard, opened in the browser
python credit_warning_monitor.py --sifma-file US-Corporate-Bonds-Statistics-SIFMA.xlsx --html report.html --open

# JSON snapshot for other tools
python credit_warning_monitor.py --sifma-file US-Corporate-Bonds-Statistics-SIFMA.xlsx --json latest.json

# Your own issuance series instead of SIFMA (CSV with columns: date,volume in $bn)
python credit_warning_monitor.py --hy-csv my_issuance.csv
```

Example terminal output:
```
3) CREDIT CROSS-CHECKS
   CCC OAS 12.67%  (100% pctl 3y, 1m +186bp)  vs HY 9.51% (+141bp 1m)  [RED]
   HYG/LQD 1m -0.1%  (HYG -2.0%)  [GREEN]
   -> overall: RED
```

### Scheduling (Windows)

`run_monitor.bat` regenerates `report.html` and `latest.json` and writes a log. To run it every day, point a **Task Scheduler** basic task at it. The FRED and price data refresh on each run. The dashboard footer warns when the SIFMA file is more than 40 days old.

## Tests

The tests run offline and do not need the network or real SIFMA data. They build a synthetic workbook that copies SIFMA's layout.

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

They cover the mixed-row workbook parser, the issuance scoring and the quiet-shutdown flag, the CCC and HYG/LQD cross-checks with their driver labels, and the chart-axis formatting.

## Limitations

- **Thresholds are judgement-based and have not been backtested.** A natural next step is to calibrate them against past drawdowns (2000, 2007, 2015–16, 2018, 2020, 2022), counting both hits and false alarms.
- **FRED now publishes only about 3 years of ICE BofA spread history**, so "100th percentile" means the highest level in the available window, not an all-time high.
- **The CCC index mixes performing and distressed bonds.** A few large names entering distress can move it more than broad repricing would.
- **SLOOS is quarterly.** It is the slowest signal on the board and also the one with the most lead time.

## Running on AWS

The monitor also runs as a small serverless pipeline on AWS, defined in one [AWS SAM](https://docs.aws.amazon.com/serverless-application-model/) template (`template.yaml`) and deployed with `./deploy.sh`.

```mermaid
flowchart LR
    S["EventBridge Scheduler<br/>weekdays 22:30 Amsterdam"] --> L
    U["SIFMA workbook upload<br/>s3://.../raw/sifma/"] -- S3 event --> L
    L["Lambda<br/>(Docker image from ECR)"] -- FRED key --> P["Parameter Store<br/>SecureString"]
    L --> R["S3 reports/<br/>dated + latest.html"]
    L --> H["S3 processed/history/<br/>Parquet, one row per market date"]
    L -- "colour changes,<br/>Friday summary" --> N["SNS → email"]
    R --> C["CloudFront<br/>public HTTPS report"]
    H --> G["Glue Data Catalog"] --> A["Athena SQL<br/>10 MB scan cap"]
```

| Part | What it does |
|---|---|
| **Lambda (container image)** | Runs the same fetch → compute → report code as a local run (`lambda_handler.py`). Python 3.13 image built from AWS's Lambda base image, tagged with the git commit it came from. |
| **EventBridge Scheduler** | Weekdays at 22:30 Amsterdam time, after the US close (prices from an unfinished session are ignored anyway). |
| **S3 event trigger** | Uploading a new SIFMA workbook rebuilds the report within seconds. The release date is read from inside the workbook, so a stale file re-uploaded today is still flagged as stale. |
| **History + Athena** | Each run adds a Parquet row (`history.py`). A Glue table and an Athena workgroup make it queryable with SQL; saved queries include a window-function "gaps and islands" search for every past warning episode. `backfill_history.py` rebuilt two years of market-based history with the same scoring code and no lookahead. Deliberately unpartitioned: the data is a few hundred KB and Athena bills a 10 MB minimum per query. |
| **Alerts (SNS email)** | `alerts.py`: RED moves email at once; GREEN ↔ AMBER moves must hold for 3 runs (the backfill showed most CCC episodes were 1–3 day flickers); a weekly summary every Friday. Each email is recorded so a re-run never sends it twice. |
| **Public report** | CloudFront serves only `reports/` over HTTPS through Origin Access Control; the bucket itself stays private. |

**Security and cost controls:** a least-privilege IAM role per component (the function can read and write only its own S3 folders, its own parameter, its own log group and its own topic); the FRED API key lives in Parameter Store, never in code; HTTPS-only bucket policy; 30-day log retention; Athena query results deleted after 7 days; ECR keeps the 2 newest images; a $5/month AWS Budgets alert on the account; no NAT gateway, no always-on servers. The bucket is kept if the stack is deleted, so the history survives a rebuild.

**Kept outside the template, on purpose:** the ECR repository (the image must exist before the function), the FRED key (CloudFormation can't create SecureString parameters, and a secret shouldn't pass through a template) and the account-level guardrails (budget alert, root MFA, admin user).

### Deploying

Prerequisites: an AWS account with the CLI signed in (`aws login`), Docker Desktop, an ECR repository named `credit-monitor`, and the FRED key stored as a SecureString at `/credit-monitor/fred-api-key`.

```bash
./deploy.sh prod you@example.com   # build, push, deploy the live stack (confirm the SNS email once)
./deploy.sh test                   # a throwaway copy with the schedule off and no email
aws cloudformation delete-stack --stack-name credit-monitor-test   # remove it again
```

After a new stack, run the saved query "0 - create daily_signals view" once in Athena (CloudFormation can't create Athena views).

### Cost

Designed to stay under $1 a month: Lambda, EventBridge Scheduler, SNS email and CloudFront traffic at this scale fall inside AWS's always-free allowances, leaving a few cents of S3 and ECR storage and Athena queries. *Measured monthly cost: to be added after the first full month on AWS (January 2027).*

## Project structure

```
credit_warning_monitor.py   # fetchers, evaluators, HTML renderer, CLI
lambda_handler.py           # AWS Lambda entry point
history.py                  # Parquet history rows for Athena
alerts.py                   # email rules and SNS sending
backfill_history.py         # one-off rebuild of past history
template.yaml               # AWS SAM template: the whole AWS stack
deploy.sh                   # build, push and deploy
Dockerfile                  # Lambda container image
sql/                        # Athena view and saved queries
run_monitor.bat             # Windows scheduler entry point (local runs)
tests/                      # offline tests (no network, no AWS)
docs/dashboard.png          # screenshot used above
```

---

*Not investment advice. Built for personal research into credit-cycle dynamics.*
