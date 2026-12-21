# Project walkthrough

Use this guide to explain **what the code in this repository actually does**. Adjust any resume wording to match your real responsibilities and deployment history; do not invent production volume or performance measurements.

## 90-second explanation

> PLM conversion requests can remain INITIAL, move to TRANSLATING, and then finish as COMPLETED or TERMINAL. When several dispatchers process those requests, it is difficult to see whether failures and queues are concentrated on one server.
>
> This pipeline collects one JSONL export per dispatcher through a daily Airflow DAG. Source discovery returns the available files and dynamic task mapping creates a task group for each one. Every group validates the records, writes bad rows to quarantine with a reason, enriches valid rows with Pandas, and bulk-loads them into PostgreSQL.
>
> The load is rerunnable because job events use a natural key and the aggregates are rebuilt only for affected dates. File and run audit tables tell me how many rows were read, loaded, and rejected. SQL views then calculate failure rate, backlog, throughput, average/p95 duration, and queue depth for Power BI.
>
> I also implemented a separate load-aware assignment utility. It scores healthy dispatchers using capacity-adjusted queue depth, recent conversion duration, and terminal rate, so new work does not simply rotate back to an already busy server. The monitoring facts remain unchanged; the utility only chooses a dispatcher for new work.

## What to show in a five-minute demo

1. **Open the DAG** in `airflow/dags/plm_dispatcher_monitoring.py`.
   - Point out `@daily`, dynamic `.expand()`, retries, SLA, and `ALL_DONE` finalization.
2. **Open one generated file** in `data/demo`.
   - Explain that this is synthetic input matching the dispatcher export contract.
3. **Show validation** in `src/etl/extract.py`.
   - Explain quarantine and physical source line numbers.
4. **Show the task-group expansion in Airflow** after a run.
   - Each dispatcher has extract/validate → transform → load.
5. **Run the health query** from `powerbi/dashboard_queries.sql`.
   - `ASWS-08` is the intentional high-terminal scenario.
   - `ASSS-05` is the intentional high-INITIAL scenario.
6. **Show idempotency** by triggering the same input again.
   - Explain `(job_id, event_timestamp)` upserts and affected-date summary rebuilding.
7. **Run `python -m pytest`**.
   - Tests cover lifecycle generation, validation, transformations, discovery, and load-aware routing.

## Likely interview questions

### Why Airflow instead of only a Python script?

Airflow supplies scheduling, dependency visibility, retries, timeouts, SLA monitoring, backfills, and a central operational UI. The standalone runner exists for development, but the DAG supplies production-style orchestration.

### Why dynamic mapping per file rather than per record?

Dispatcher files are natural independent batches. One mapped group per file provides parallelism without creating thousands of scheduler/metadata operations for individual jobs.

### How does the pipeline avoid duplicates?

Valid events upsert by `(job_id, event_timestamp)`. File audit rows upsert by `(run_id, source_file)`, rejects reconcile per source file, and daily summaries are deleted/rebuilt only for dates affected by the run.

### What happens if one dispatcher fails?

Its transaction rolls back and its task retries. Other dispatcher transactions remain independent. After retries, the final `ALL_DONE` task aggregates available files, marks the run PARTIAL, emits an alert, and fails the DAG so the missing source is visible.

### Why both Pandas and PostgreSQL?

Pandas is convenient for row-oriented type enrichment, status categories, flags, and duration calculations. PostgreSQL is better for transactional bulk upserts, set-based daily aggregations, p95 calculations, concurrent reads, and Power BI connectivity.

### How does load-aware routing reduce spikes compared with round-robin?

Round-robin ignores current work and worker capacity. The scoring policy includes the incoming queue slot, divides queue pressure by worker capacity, penalizes slower recent duration and terminal failures, and excludes unhealthy candidates. Unit tests demonstrate the selection behavior; a real load-spike improvement must be measured with production or benchmark data.

### How are TERMINAL jobs identified as problems?

The daily metrics count TERMINAL observations and divide by all observations. `latest_dispatcher_health` combines failure rate, initial backlog, and queue-depth thresholds, and returns a human-readable health reason.

### What would you change for a real company deployment?

Use approved collectors or object storage, real secrets and connections, environment-specific health thresholds, worker-capacity telemetry, centralized alert integrations, retention/partitioning, and deployment CI/CD. Also confirm whether business metrics should count events or distinct jobs.

## Resume-aligned description

A defensible description of this implementation is:

> Built a Python/Airflow pipeline to validate and load multi-dispatcher PLM conversion logs into PostgreSQL, using dynamic task mapping, retries, SLAs, and alerts; added load-aware dispatcher selection, pytest coverage, Docker Compose deployment, and daily Power BI metrics for throughput, terminal failures, backlog, and queue depth.

Only describe it as company production work if that reflects your actual experience. If it was recreated as a portfolio implementation, say that directly and focus the discussion on the architecture and working demonstration.
