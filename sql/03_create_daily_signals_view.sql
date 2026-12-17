-- One row per market date. A date can have both a backfilled row and a row
-- from the daily run; the daily run wins (it has all three legs), and for
-- repeated daily runs the most recent wins.
CREATE OR REPLACE VIEW credit_monitor.daily_signals AS
SELECT *
FROM (
  SELECT h.*,
         ROW_NUMBER() OVER (
           PARTITION BY market_date
           ORDER BY CASE source WHEN 'daily_run' THEN 0 ELSE 1 END, run_date DESC
         ) AS row_rank
  FROM credit_monitor.history_raw h
)
WHERE row_rank = 1;
