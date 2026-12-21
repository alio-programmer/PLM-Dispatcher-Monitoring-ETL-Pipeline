# PLM Conversion Dispatcher Monitoring Pipeline

A runnable data-engineering project for monitoring 3D conversion requests across PLM dispatchers. Airflow collects dispatcher JSONL exports in parallel, validates and quarantines bad rows, loads PostgreSQL through Pandas-backed transformations, and refreshes daily tables for a Power BI operations dashboard.

**The included generator creates synthetic data.** No proprietary PLM exports or company credentials are included. Replace the source directory and credentials when connecting real dispatcher logs.

## What it demonstrates

- **Airflow orchestration:** a daily DAG with dynamic task mapping, one task group per dispatcher export, retries, exponential backoff, execution timeouts, SLAs, and failure/partial-run alerts.
- **Data quality:** required-field, null, type, state, timestamp, chronology, numeric, and duplicate checks. Malformed JSON is quarantined with its physical source line number.
- **PostgreSQL ETL:** transactional `COPY`, natural-key upserts, current quarantine reconciliation, file/run lineage, and affected-date aggregate refreshes.
- **Dispatcher monitoring:** INITIAL, TRANSLATING, COMPLETED, and TERMINAL volumes; throughput; failure and backlog rates; average/p95 duration; queue depth; and dispatcher health.
- **Load-aware assignment:** capacity-normalized queue depth, recent duration/EWMA, and terminal-rate scoring instead of round-robin. Historical events are never reassigned.
- **Reproducibility:** deterministic synthetic exports, pytest unit coverage, Docker Compose, and Power BI model/measure instructions.

## Architecture

```mermaid
flowchart LR
    A[Dispatcher JSONL exports] --> B[Airflow source discovery]
    B --> C[Dynamic task group per dispatcher]
    C --> D[Extract + validate]
    D --> E[Pandas transform]
    D --> Q[Rejected-record quarantine]
    E --> F[(PostgreSQL job events)]
    Q --> F
    F --> G[Daily dispatcher + region metrics]
    G --> H[Power BI dashboard]
    I[Queue depth + recent duration + terminal rate] --> J[Load-aware assignment utility]
```

`TERMINAL` represents a failed conversion in this project. `INITIAL` and `TRANSLATING` represent backlog/in-progress work. The event table preserves observations; `latest_job_states` provides the latest state per job.

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for design decisions and [docs/PROJECT_WALKTHROUGH.md](docs/PROJECT_WALKTHROUGH.md) for a demonstration and interview explanation.

## Project layout

```text
airflow/dags/plm_dispatcher_monitoring.py  # Daily dynamically mapped DAG
src/etl/extract.py                         # JSONL reader + validation/quarantine
src/etl/transform.py                       # Pandas enrichment
src/etl/load.py                            # COPY, upserts, lineage, aggregates
src/database/init/01_schema.sql            # Warehouse tables and dashboard views
src/database/refresh_metrics.sql           # Idempotent affected-date summaries
src/dispatch/load_balancer.py              # Load-aware routing algorithm
src/simulator/                             # Deterministic synthetic source exports
scripts/run_pipeline.py                    # Same ETL without Airflow
powerbi/                                   # Report guide, DAX, validation queries
tests/                                     # Unit tests
docker-compose.yaml                        # Airflow + two PostgreSQL databases
```

Airflow metadata and warehouse data use **separate PostgreSQL services**, mirroring the separation between orchestration state and business data.

## Quick start: local Flask web dashboard (no Power BI required)

If you don't have Power BI Desktop (or Docker running), launch the built-in Flask dashboard covering all three Power BI report pages (`Operations Overview`, `Dispatcher Health`, and `Pipeline Data Quality`). See [docs/DASHBOARD.md](docs/DASHBOARD.md) for full architecture, visual walkthrough, API routes, and Power BI measure parity.

![PLM Dispatcher Monitoring Flask Dashboard — Operations Overview](docs/images/overview-dark.png)

```powershell
python -m pip install -e ".[dashboard,dev]"
python scripts/run_dashboard.py
```

Open <http://127.0.0.1:5000>. When PostgreSQL (`localhost:5433/plm_monitoring`) is running, the dashboard connects to it live; when offline, it automatically builds a local SQLite mirror from `data/demo/` (7-day synthetic 17-field dataset with intentional anomalies and quarantined rows) and lets you switch to `data/raw/` (read-only legacy 7-field exports) right from the sidebar.

## Quick start: full Docker demo

Prerequisites: Docker Desktop with its Linux engine running, plus Power BI Desktop if you want to build the report.

1. **Create local configuration**

   ```powershell
   Copy-Item .env.example .env
   ```

   The defaults are local-demo credentials only. Change them for any shared environment.

2. **Generate 10 dispatcher exports** (1,000 jobs each by default)

   ```powershell
   docker compose --profile tools run --rm --build data-generator
   ```

   Files are written to `data/demo`, separate from `data/raw`. Generation is deterministic for `DEMO_DATE` and the fixed seed. To regenerate, use a new `DATA_SET` directory or remove only the generated demo files.

3. **Start PostgreSQL and Airflow**

   ```powershell
   docker compose up -d --build
   docker compose ps
   ```

4. **Run the DAG**

   Open <http://localhost:8080>, sign in with `admin` / `admin` (unless changed), unpause `plm_dispatcher_monitoring`, and trigger it. The **process_dispatchers** group expands across all discovered files.

5. **Inspect monitoring output**

   Connect Power BI using [powerbi/README.md](powerbi/README.md), or run:

   ```sql
   SELECT dispatcher_id, health_status, health_reason,
          total_jobs, terminal_jobs, failure_rate_pct,
          initial_backlog_pct, max_queue_depth
   FROM latest_dispatcher_health
   ORDER BY failure_rate_pct DESC;
   ```

   The synthetic scenarios intentionally make `dispatcher-ASWS-08` failure-prone and `dispatcher-ASSS-05` backlog-prone.

## Run the ETL locally without Airflow

This is useful for development and for explaining the code without operating the scheduler.

Use Python 3.11 or 3.12:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
python -m simulator.main --output-dir data/demo --jobs 1000 --date 2026-12-22
docker compose up -d postgres-warehouse
python scripts/run_pipeline.py --raw-dir data/demo --logical-date 2026-12-22
```

The local runner uses a thread pool for independent dispatcher files but calls the **same** extract, transform, load, and summary functions as the DAG. Set `--workers 1` for a sequential debugging session.

Useful commands:

```powershell
python -m pytest                         # unit tests
python scripts/run_pipeline.py --help   # local runner options
python -m simulator.main --help         # generator options
docker compose config                   # resolved Compose validation
```

## Source contract

One UTF-8 JSON object per line, one file per dispatcher. The original seven fields are sufficient:

```json
{
  "job_id": "DISPATCHER-USWS-01-20261222-JOB-0000001",
  "dispatcher_id": "dispatcher-USWS-01",
  "region": "us-east",
  "item": "A123456/0Z",
  "product_line": "Electronics",
  "state": "COMPLETED",
  "timestamp": "2026-12-22T10:15:00+00:00"
}
```

Optional fields used by richer dashboards are `queued_at`, `started_at`, `finished_at`, `duration_seconds`, `queue_depth`, `file_size_mb`, `source_format`, `target_format`, `error_code`, and `error_message`.

For daily ingestion, place exports in either:

```text
data/raw/YYYYMMDD/*.jsonl
# or
data/raw/YYYY/MM/DD/*.jsonl
```

If the logical-date partition does not exist, flat `*.jsonl` files are used for demo/backfill convenience. An existing empty dated partition returns no files rather than accidentally reading stale flat files.

## Database objects

| Object | Purpose |
|---|---|
| `conversion_job_events` | Validated observations; key `(job_id, event_timestamp)` |
| `rejected_records` | Current rejected row, source lineage, reason, and raw JSON |
| `etl_runs`, `etl_file_runs` | Operational audit and per-file counts/checksums |
| `daily_dispatcher_metrics` | Power BI fact table by day and dispatcher |
| `daily_region_metrics` | Regional rollup |
| `latest_job_states` | Latest observed state per conversion job |
| `latest_dispatcher_health` | Latest health label and explanation per dispatcher |
| `daily_data_quality` | Run-level ingestion/rejection trend |

Default local connection: `localhost:5433`, database `plm_monitoring`, user `plm`. Docker Compose reads `.env` for credentials and ports. For a non-default database when using the local Python runner, also set `WAREHOUSE_DATABASE_URL` in your shell; containers receive the internal PostgreSQL hostname automatically.

```powershell
$env:WAREHOUSE_DATABASE_URL = "postgresql://plm:your_password@localhost:5433/plm_monitoring"
```

## Reliability behavior

- **Idempotency:** valid events upsert by job ID and event timestamp; file audit rows upsert by run and source file; aggregates delete/rebuild only affected dates.
- **Isolation:** each dispatcher loads in one transaction, so another dispatcher's failure does not roll back successful files.
- **Partial failure:** the final Airflow task uses `ALL_DONE`, refreshes available data, marks the audit `PARTIAL`, alerts, and fails the DAG for investigation.
- **Corrected sources:** rerunning a file removes stale quarantine rows for records that are now valid.
- **Alerts:** failures and SLA misses are logged and can also POST JSON to `ALERT_WEBHOOK_URL`. Alert delivery errors do not hide the original task error.

## Moving from demo to real dispatcher exports

1. Replace generated files with approved, sanitized exports or implement collectors that write the documented JSONL contract.
2. Store credentials in a secrets manager/Airflow connection rather than `.env`.
3. Set real worker capacities and duration targets for `LoadAwareDispatcher`; supply terminal rates as fractions (`0.05`, not `5.0`).
4. Adjust health thresholds and SLA durations to actual operating agreements.
5. Keep dynamic mapping at file/batch level. Creating one Airflow task per conversion job would overload the metadata database.
6. For larger scale, move workers to Celery/Kubernetes, partition event tables by month, and collect into object storage before loading.

No unsupported production percentage improvement is claimed in this repository. The tests prove routing behavior and data correctness; any resume performance number should come from measurements in the environment where it was actually deployed.
