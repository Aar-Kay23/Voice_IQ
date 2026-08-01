-- Run this as a privileged MySQL admin, then use these credentials only for voiceiq-nothing-mcp.
-- Replace the password before running.
CREATE USER IF NOT EXISTS 'voiceiq_readonly'@'%' IDENTIFIED BY 'REPLACE_WITH_STRONG_PASSWORD';
GRANT SELECT ON nothing.customer_master TO 'voiceiq_readonly'@'%';
GRANT SELECT ON nothing.jobsheet_data TO 'voiceiq_readonly'@'%';
FLUSH PRIVILEGES;

