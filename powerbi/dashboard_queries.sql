-- Current dispatchers requiring attention.
SELECT
    metric_date,
    dispatcher_id,
    region,
    health_status,
    health_reason,
    total_jobs,
    terminal_jobs,
    failure_rate_pct,
    initial_backlog_pct,
    max_queue_depth,
    avg_duration_seconds,
    p95_duration_seconds
FROM latest_dispatcher_health
ORDER BY
    CASE health_status WHEN 'CRITICAL' THEN 1 WHEN 'WARNING' THEN 2 ELSE 3 END,
    failure_rate_pct DESC;

-- Daily operating trend for the selected report period.
SELECT
    metric_date,
    SUM(total_jobs) AS total_jobs,
    SUM(completed_jobs) AS completed_jobs,
    SUM(terminal_jobs) AS terminal_jobs,
    ROUND(SUM(terminal_jobs) * 100.0 / NULLIF(SUM(total_jobs), 0), 2) AS failure_rate_pct,
    SUM(throughput_per_hour) AS throughput_per_hour
FROM daily_dispatcher_metrics
GROUP BY metric_date
ORDER BY metric_date;

-- Regional comparison.
SELECT
    metric_date,
    region,
    dispatcher_count,
    total_jobs,
    terminal_jobs,
    failure_rate_pct,
    throughput_per_hour,
    max_queue_depth
FROM daily_region_metrics
ORDER BY metric_date DESC, failure_rate_pct DESC;

-- Reconciliation: every state should add back to total_jobs.
SELECT
    metric_date,
    dispatcher_id,
    total_jobs,
    completed_jobs + terminal_jobs + initial_jobs + translating_jobs AS state_total,
    total_jobs - (completed_jobs + terminal_jobs + initial_jobs + translating_jobs) AS difference
FROM daily_dispatcher_metrics
WHERE total_jobs <> completed_jobs + terminal_jobs + initial_jobs + translating_jobs;

-- Data-quality trend and latest rejected records.
SELECT * FROM daily_data_quality ORDER BY metric_date DESC;
SELECT source_file, source_row, error_messages, raw_record, rejected_at
FROM rejected_records
ORDER BY rejected_at DESC
LIMIT 100;
