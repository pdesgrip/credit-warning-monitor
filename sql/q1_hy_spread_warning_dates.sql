-- Every date the HY spread was no longer "benign" (at or above the median of
-- its own 3-year range), with the CCC check alongside for context.
SELECT market_date, hy_oas_pct, hy_oas_pctl_3y, hy_oas_chg_1m_bp, ccc_status
FROM credit_monitor.daily_signals
WHERE NOT hy_spread_benign
ORDER BY market_date DESC;
