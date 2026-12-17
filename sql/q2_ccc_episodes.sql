-- CCC warning episodes: each run of consecutive trading days at AMBER or RED,
-- with its start, end, length and peak spread. A classic "gaps and islands"
-- query: rows in the same episode share the same (row number - warning count).
WITH flagged AS (
  SELECT market_date, ccc_oas_pct,
         ccc_status IN ('AMBER', 'RED') AS warning,
         ROW_NUMBER() OVER (ORDER BY market_date) AS n
  FROM credit_monitor.daily_signals
  WHERE ccc_status IS NOT NULL
),
grouped AS (
  SELECT *, n - ROW_NUMBER() OVER (PARTITION BY warning ORDER BY market_date) AS episode
  FROM flagged
)
SELECT MIN(market_date) AS started,
       MAX(market_date) AS ended,
       COUNT(*)         AS trading_days,
       MAX(ccc_oas_pct) AS peak_ccc_oas_pct
FROM grouped
WHERE warning
GROUP BY episode
ORDER BY started DESC;
