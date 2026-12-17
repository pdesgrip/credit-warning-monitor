-- How many trading days each month the cross-checks spent at each colour.
SELECT date_trunc('month', market_date) AS month,
       COUNT_IF(cross_checks_status = 'GREEN') AS green_days,
       COUNT_IF(cross_checks_status = 'AMBER') AS amber_days,
       COUNT_IF(cross_checks_status = 'RED')   AS red_days
FROM credit_monitor.daily_signals
GROUP BY 1
ORDER BY 1 DESC;
