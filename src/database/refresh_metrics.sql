-- Recompute only dates touched by this run.  The transaction in load.py makes
-- each refresh idempotent and prevents partially visible daily aggregates.
CREATE TEMP TABLE affected_metric_dates ON COMMIT DROP AS
SELECT DISTINCT CAST(event_timestamp AT TIME ZONE 'UTC' AS DATE) AS metric_date
FROM conversion_job_events
WHERE ingestion_run_id = %(run_id)s;

DELETE FROM daily_dispatcher_metrics
WHERE metric_date IN (SELECT metric_date FROM affected_metric_dates);

INSERT INTO daily_dispatcher_metrics (
    metric_date,
    dispatcher_id,
    region,
    total_jobs,
    completed_jobs,
    terminal_jobs,
    initial_jobs,
    translating_jobs,
    failure_rate_pct,
    initial_backlog_pct,
    throughput_per_hour,
    avg_duration_seconds,
    p95_duration_seconds,
    avg_queue_depth,
    max_queue_depth,
    refreshed_at
)
SELECT
    CAST(event_timestamp AT TIME ZONE 'UTC' AS DATE) AS metric_date,
    dispatcher_id,
    region,
    COUNT(*) AS total_jobs,
    COUNT(*) FILTER (WHERE state = 'COMPLETED') AS completed_jobs,
    COUNT(*) FILTER (WHERE state = 'TERMINAL') AS terminal_jobs,
    COUNT(*) FILTER (WHERE state = 'INITIAL') AS initial_jobs,
    COUNT(*) FILTER (WHERE state = 'TRANSLATING') AS translating_jobs,
    ROUND(COUNT(*) FILTER (WHERE state = 'TERMINAL') * 100.0 / NULLIF(COUNT(*), 0), 2) AS failure_rate_pct,
    ROUND(COUNT(*) FILTER (WHERE state = 'INITIAL') * 100.0 / NULLIF(COUNT(*), 0), 2) AS initial_backlog_pct,
    ROUND(COUNT(*) FILTER (WHERE state = 'COMPLETED') / 24.0, 2) AS throughput_per_hour,
    ROUND(AVG(duration_seconds) FILTER (WHERE duration_seconds IS NOT NULL), 2) AS avg_duration_seconds,
    ROUND((PERCENTILE_CONT(0.95) WITHIN GROUP (ORDER BY duration_seconds)
        FILTER (WHERE duration_seconds IS NOT NULL))::numeric, 2) AS p95_duration_seconds,
    ROUND(AVG(queue_depth), 2) AS avg_queue_depth,
    MAX(queue_depth) AS max_queue_depth,
    NOW()
FROM conversion_job_events
WHERE CAST(event_timestamp AT TIME ZONE 'UTC' AS DATE) IN (
    SELECT metric_date FROM affected_metric_dates
)
GROUP BY 1, 2, 3;

DELETE FROM daily_region_metrics
WHERE metric_date IN (SELECT metric_date FROM affected_metric_dates);

INSERT INTO daily_region_metrics (
    metric_date,
    region,
    dispatcher_count,
    total_jobs,
    completed_jobs,
    terminal_jobs,
    failure_rate_pct,
    throughput_per_hour,
    avg_duration_seconds,
    max_queue_depth,
    refreshed_at
)
SELECT
    CAST(event_timestamp AT TIME ZONE 'UTC' AS DATE) AS metric_date,
    region,
    COUNT(DISTINCT dispatcher_id) AS dispatcher_count,
    COUNT(*) AS total_jobs,
    COUNT(*) FILTER (WHERE state = 'COMPLETED') AS completed_jobs,
    COUNT(*) FILTER (WHERE state = 'TERMINAL') AS terminal_jobs,
    ROUND(COUNT(*) FILTER (WHERE state = 'TERMINAL') * 100.0 / NULLIF(COUNT(*), 0), 2) AS failure_rate_pct,
    ROUND(COUNT(*) FILTER (WHERE state = 'COMPLETED') / 24.0, 2) AS throughput_per_hour,
    ROUND(AVG(duration_seconds) FILTER (WHERE duration_seconds IS NOT NULL), 2) AS avg_duration_seconds,
    MAX(queue_depth) AS max_queue_depth,
    NOW()
FROM conversion_job_events
WHERE CAST(event_timestamp AT TIME ZONE 'UTC' AS DATE) IN (
    SELECT metric_date FROM affected_metric_dates
)
GROUP BY 1, 2;
