-- PostgreSQL warehouse schema for synthetic PLM dispatcher monitoring.
-- Safe to run repeatedly during local setup.

CREATE TABLE IF NOT EXISTS conversion_job_events (
    job_id                  TEXT NOT NULL,
    event_timestamp         TIMESTAMPTZ NOT NULL,
    dispatcher_id           TEXT NOT NULL,
    region                  TEXT NOT NULL,
    item_id                 TEXT NOT NULL,
    product_line            TEXT NOT NULL,
    state                   TEXT NOT NULL CHECK (
        state IN ('INITIAL', 'TRANSLATING', 'COMPLETED', 'TERMINAL')
    ),
    queued_at               TIMESTAMPTZ NOT NULL,
    started_at              TIMESTAMPTZ,
    finished_at             TIMESTAMPTZ,
    duration_seconds        NUMERIC(14, 3) CHECK (duration_seconds >= 0),
    queue_depth             INTEGER NOT NULL DEFAULT 0 CHECK (queue_depth >= 0),
    file_size_mb            NUMERIC(14, 2) CHECK (file_size_mb >= 0),
    source_format           TEXT,
    target_format           TEXT,
    error_code              TEXT,
    error_message           TEXT,
    source_file             TEXT NOT NULL,
    source_row              INTEGER NOT NULL,
    ingestion_run_id        TEXT NOT NULL,
    ingested_at             TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (job_id, event_timestamp)
);

CREATE INDEX IF NOT EXISTS idx_job_events_dispatcher_date
    ON conversion_job_events (dispatcher_id, (CAST(event_timestamp AT TIME ZONE 'UTC' AS DATE)));
CREATE INDEX IF NOT EXISTS idx_job_events_state
    ON conversion_job_events (state);
CREATE INDEX IF NOT EXISTS idx_job_events_ingestion_run
    ON conversion_job_events (ingestion_run_id);

CREATE TABLE IF NOT EXISTS rejected_records (
    source_file             TEXT NOT NULL,
    source_row              INTEGER NOT NULL,
    ingestion_run_id        TEXT NOT NULL,
    error_messages          TEXT NOT NULL,
    raw_record              JSONB,
    rejected_at             TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (source_file, source_row)
);

CREATE INDEX IF NOT EXISTS idx_rejected_records_run
    ON rejected_records (ingestion_run_id);

CREATE TABLE IF NOT EXISTS etl_runs (
    run_id                  TEXT PRIMARY KEY,
    logical_date            DATE NOT NULL,
    status                  TEXT NOT NULL,
    started_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at             TIMESTAMPTZ,
    expected_files          INTEGER NOT NULL DEFAULT 0,
    loaded_files            INTEGER NOT NULL DEFAULT 0,
    records_read            INTEGER NOT NULL DEFAULT 0,
    valid_records           INTEGER NOT NULL DEFAULT 0,
    rejected_records        INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS etl_file_runs (
    run_id                  TEXT NOT NULL REFERENCES etl_runs(run_id),
    source_file             TEXT NOT NULL,
    dispatcher_id           TEXT NOT NULL,
    source_checksum         TEXT NOT NULL,
    records_read            INTEGER NOT NULL,
    valid_records           INTEGER NOT NULL,
    rejected_records        INTEGER NOT NULL,
    loaded_at               TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (run_id, source_file)
);

CREATE TABLE IF NOT EXISTS daily_dispatcher_metrics (
    metric_date             DATE NOT NULL,
    dispatcher_id           TEXT NOT NULL,
    region                  TEXT NOT NULL,
    total_jobs              INTEGER NOT NULL,
    completed_jobs          INTEGER NOT NULL,
    terminal_jobs           INTEGER NOT NULL,
    initial_jobs            INTEGER NOT NULL,
    translating_jobs        INTEGER NOT NULL,
    failure_rate_pct        NUMERIC(8, 2) NOT NULL,
    initial_backlog_pct     NUMERIC(8, 2) NOT NULL,
    throughput_per_hour     NUMERIC(12, 2) NOT NULL,
    avg_duration_seconds    NUMERIC(14, 2),
    p95_duration_seconds    NUMERIC(14, 2),
    avg_queue_depth         NUMERIC(14, 2) NOT NULL,
    max_queue_depth         INTEGER NOT NULL,
    refreshed_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (metric_date, dispatcher_id)
);

CREATE INDEX IF NOT EXISTS idx_daily_dispatcher_region
    ON daily_dispatcher_metrics (metric_date, region);

CREATE TABLE IF NOT EXISTS daily_region_metrics (
    metric_date             DATE NOT NULL,
    region                  TEXT NOT NULL,
    dispatcher_count        INTEGER NOT NULL,
    total_jobs              INTEGER NOT NULL,
    completed_jobs          INTEGER NOT NULL,
    terminal_jobs           INTEGER NOT NULL,
    failure_rate_pct        NUMERIC(8, 2) NOT NULL,
    throughput_per_hour     NUMERIC(12, 2) NOT NULL,
    avg_duration_seconds    NUMERIC(14, 2),
    max_queue_depth         INTEGER NOT NULL,
    refreshed_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (metric_date, region)
);

CREATE OR REPLACE VIEW latest_job_states AS
SELECT DISTINCT ON (job_id)
    job_id,
    event_timestamp,
    dispatcher_id,
    region,
    item_id,
    product_line,
    state,
    queue_depth,
    duration_seconds,
    error_code,
    error_message
FROM conversion_job_events
ORDER BY job_id, event_timestamp DESC;

CREATE OR REPLACE VIEW latest_dispatcher_health AS
WITH latest AS (
    SELECT DISTINCT ON (dispatcher_id)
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
        max_queue_depth
    FROM daily_dispatcher_metrics
    ORDER BY dispatcher_id, metric_date DESC
)
SELECT
    *,
    CASE
        WHEN failure_rate_pct >= 10 OR max_queue_depth >= 100 THEN 'CRITICAL'
        WHEN failure_rate_pct >= 5 OR initial_backlog_pct >= 15 OR max_queue_depth >= 50 THEN 'WARNING'
        ELSE 'HEALTHY'
    END AS health_status,
    TRIM(BOTH '; ' FROM CONCAT(
        CASE WHEN failure_rate_pct >= 10 THEN 'High terminal rate; ' ELSE '' END,
        CASE WHEN initial_backlog_pct >= 15 THEN 'Initial-state backlog; ' ELSE '' END,
        CASE WHEN max_queue_depth >= 100 THEN 'Queue depth threshold exceeded; ' ELSE '' END
    )) AS health_reason
FROM latest;

CREATE OR REPLACE VIEW daily_data_quality AS
SELECT
    logical_date AS metric_date,
    COUNT(*) AS pipeline_runs,
    SUM(records_read) AS records_read,
    SUM(valid_records) AS valid_records,
    SUM(rejected_records) AS rejected_records,
    ROUND(
        SUM(rejected_records) * 100.0 / NULLIF(SUM(records_read), 0),
        2
    ) AS rejection_rate_pct,
    MAX(finished_at) AS last_finished_at
FROM etl_runs
WHERE status IN ('COMPLETED', 'PARTIAL', 'NO_DATA')
GROUP BY logical_date;
