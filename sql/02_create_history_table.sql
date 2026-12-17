-- Registers the Parquet files in processed/history/ as a table in the Glue
-- Data Catalog. No data is copied: Athena reads the files in S3 at query time.
-- Columns must match history.SCHEMA (Parquet columns are matched by name).
CREATE EXTERNAL TABLE IF NOT EXISTS credit_monitor.history_raw (
  market_date          date,
  run_date             date,
  source               string,
  composite            string,
  sloos_status         string,
  sloos_ci_large_pct   double,
  sloos_ci_small_pct   double,
  sloos_cards_pct      double,
  issuance_status      string,
  issuance_as_of       string,
  issuance_ratio       double,
  issuance_recent_yoy  double,
  quiet_shutdown       boolean,
  hy_oas_pct           double,
  hy_oas_pctl_3y       double,
  hy_oas_chg_1m_bp     double,
  hy_spread_benign     boolean,
  ccc_oas_pct          double,
  ccc_pctl_3y          double,
  ccc_chg_1m_bp        double,
  ccc_gap_vs_hy_pct    double,
  ccc_gap_chg_1m_bp    double,
  ccc_status           string,
  hyg_lqd_chg_1m       double,
  hyg_chg_1m           double,
  hyg_lqd_status       string,
  hyg_lqd_driver       string,
  cross_checks_status  string
)
STORED AS PARQUET
LOCATION 's3://credit-monitor-426919304451/processed/history/';
