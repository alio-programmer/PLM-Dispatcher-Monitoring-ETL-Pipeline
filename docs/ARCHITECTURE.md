# Architecture and design decisions

## 1. Processing model

The pipeline processes **state observations**, not only completed jobs. A source row tells monitoring when a job was observed as INITIAL, TRANSLATING, COMPLETED, or TERMINAL. This is why the event natural key is `(job_id, event_timestamp)` instead of only `job_id`.

```text
source discovery (dated partition or flat demo files)
  └─ dynamic dispatcher task group
       ├─ JSONL read and schema/null/type/chronology validation
       ├─ valid.jsonl + rejected.jsonl in a run-specific work directory
       ├─ Pandas state/duration/flag enrichment
       └─ one PostgreSQL transaction: COPY staging → upsert events + reconcile rejects + audit file
  └─ final ALL_DONE task
       ├─ identify event dates touched by this run
       ├─ rebuild daily dispatcher and region aggregates for those dates
       └─ close etl_runs as COMPLETED, PARTIAL, or NO_DATA
```

The work directory is an explicit task boundary. Airflow XComs carry small manifests and counts, not thousands of job records.

## 2. Why dynamic mapping at dispatcher-file level

Each dispatcher export is independent and can be processed concurrently. Dynamic task mapping lets Airflow create task-group instances only for files present in that run, avoiding ten hard-coded branches. It is deliberately **not one task per conversion record**, which would create metadata-database overhead and make the scheduler the bottleneck.

The Docker demo limits active tasks per DAG to four. LocalExecutor is adequate for a single-machine demonstration; Celery or Kubernetes workers can execute the same task interface at larger scale.

## 3. Data-quality contract

Validation covers:

- required fields and nonblank identifiers;
- scalar text fields and canonical uppercase states;
- ISO-8601 timestamps, normalized to UTC;
- queue/file-size/duration numeric domains and integer queue depth;
- queue → start → finish chronology;
- duplicate `(job_id, timestamp)` observations within a source file;
- malformed JSON, blank lines, and non-object JSON values.

Valid rows and rejected rows are both auditable. Rejections include source file, physical line number, semicolon-separated reasons, and the original JSON value. A bad row does not discard a healthy dispatcher file.

The validator accepts the original seven-field export for backward compatibility. If lifecycle fields are present, missing duration is derived from start/finish timestamps. TERMINAL without an error code receives `UNSPECIFIED_ERROR` rather than a null root-cause placeholder.

## 4. PostgreSQL consistency and reruns

Each dispatcher transaction creates a temporary staging table with `ON COMMIT DROP`, streams records through PostgreSQL `COPY`, and performs an `INSERT ... ON CONFLICT ... DO UPDATE`. This combines efficient bulk loading with rerunnable natural keys.

Rejected rows are reconciled per source file: old rejects are removed before current rejects are inserted. Thus fixing a malformed record does not leave a stale rejection. Daily run/file tables retain historical ingestion counts.

Source exports are treated as immutable batches. Upserts correct events with the same natural key, but an event removed entirely from a later export is not deleted from the warehouse. A production source requiring full snapshot reconciliation should use a batch-specific staging table and an explicit expiry/soft-delete policy.

Aggregation is SQL-based because set operations and `percentile_cont` are executed where the data lives. A temporary affected-date table limits deletes/rebuilds to dates touched by the current run. The final task runs with `ALL_DONE`, preserving successful dispatcher output when another source fails.

### Definitions

- **Failure rate:** TERMINAL observations / all observations × 100.
- **Initial backlog:** INITIAL observations / all observations × 100.
- **Throughput/hour:** COMPLETED observations / 24 for a daily batch.
- **Duration:** supplied conversion duration, or finished minus started when available.
- **Health:** CRITICAL at ≥10% failures or max queue ≥100; WARNING at ≥5% failures, ≥15% INITIAL, or max queue ≥50. These are demo thresholds, not universal SLAs.

If real source files contain repeated snapshots, decide whether daily counts mean observations, distinct jobs, or transitions and adjust the SQL accordingly. This implementation explicitly uses observations and provides `latest_job_states` for current-state analysis.

## 5. Load-aware assignment

`src/dispatch/load_balancer.py` is an independent decision component for **new** work. Monitoring records retain the dispatcher that actually executed them.

For each healthy candidate:

```text
queue pressure    = (queue_depth + 1) / worker_capacity
latency pressure  = max(recent_duration, 10% of target) / target_duration
score             = 0.55 × queue pressure
                  + 0.35 × latency pressure
                  + 0.10 × terminal_rate
```

Weights are normalized after construction. The `+1` accounts for the incoming request. Capacity normalization prevents treating a four-worker pool and a single worker as equivalent. A small duration floor provides a warm start for candidates with little/no history. `observe()` updates an exponentially weighted moving average, and dispatcher ID breaks equal-score ties deterministically. Unhealthy candidates are excluded; no healthy candidate is an explicit error.

The inputs are intentionally simple values, making the policy testable without Airflow or PostgreSQL. A production adapter can read live queue telemetry and recent job durations, persist decisions, and add circuit breakers or locality constraints.

## 6. Alerting and SLAs

Task failure, partial-run, and SLA callbacks log structured JSON. Setting `ALERT_WEBHOOK_URL` additionally sends that JSON to a configured HTTP endpoint. Delivery has a five-second timeout and catches its own errors so it cannot mask the original task failure.

Airflow SLA miss notifications apply to scheduled runs; manually triggered runs do not provide the same SLA semantics. Execution timeouts and retries still apply.

## 7. Security and production boundaries

- Bundled data and error messages are synthetic.
- Demo credentials are intentionally marked local-only.
- Source mounts are read-only inside Airflow containers; only data/logs are writable.
- Webhook URLs and database credentials should come from approved secret storage in a shared environment.
- Real PLM adapters belong at the source/collector boundary; validation and warehouse logic need not change if they emit the same JSONL contract.
