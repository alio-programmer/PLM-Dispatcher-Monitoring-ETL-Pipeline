"""Transactional PostgreSQL loading and daily aggregate refresh."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

DATABASE_PACKAGE = Path(__file__).resolve().parents[1] / "database"
SCHEMA_PATH = DATABASE_PACKAGE / "init" / "01_schema.sql"
REFRESH_SQL_PATH = DATABASE_PACKAGE / "refresh_metrics.sql"
JOB_COLUMNS = (
    "job_id",
    "dispatcher_id",
    "region",
    "item_id",
    "product_line",
    "state",
    "event_timestamp",
    "queued_at",
    "started_at",
    "finished_at",
    "duration_seconds",
    "queue_depth",
    "file_size_mb",
    "source_format",
    "target_format",
    "error_code",
    "error_message",
    "source_file",
    "source_row",
    "ingestion_run_id",
)


def database_dsn() -> str:
    return os.getenv(
        "WAREHOUSE_DATABASE_URL",
        "postgresql://plm:plm_local_password@localhost:5433/plm_monitoring",
    )


def initialize_database(dsn: str | None = None) -> None:
    with psycopg.connect(dsn or database_dsn()) as connection:
        connection.execute(SCHEMA_PATH.read_text(encoding="utf-8"))


def start_run(
    run_id: str, logical_date: str, expected_files: int = 0, dsn: str | None = None
) -> dict[str, Any]:
    initialize_database(dsn)
    with psycopg.connect(dsn or database_dsn()) as connection:
        connection.execute(
            """
            INSERT INTO etl_runs (run_id, logical_date, status, expected_files)
            VALUES (%(run_id)s, %(logical_date)s, 'RUNNING', %(expected_files)s)
            ON CONFLICT (run_id) DO UPDATE SET
                logical_date = EXCLUDED.logical_date,
                status = 'RUNNING',
                started_at = NOW(),
                finished_at = NULL,
                expected_files = EXCLUDED.expected_files,
                loaded_files = 0,
                records_read = 0,
                valid_records = 0,
                rejected_records = 0
            """,
            {
                "run_id": run_id,
                "logical_date": logical_date,
                "expected_files": expected_files,
            },
        )
    return {"run_id": run_id, "logical_date": logical_date}


def _read_jsonl(file_path: str | Path) -> list[dict[str, Any]]:
    with Path(file_path).open("r", encoding="utf-8") as source:
        return [json.loads(line) for line in source if line.strip()]


def _job_row(record: dict[str, Any], run_id: str) -> tuple[Any, ...]:
    values = {
        **record,
        "item_id": record["item"],
        "event_timestamp": record["timestamp"],
        "ingestion_run_id": run_id,
    }
    return tuple(values.get(column) for column in JOB_COLUMNS)


def _copy_jobs(
    connection: psycopg.Connection, records: list[dict[str, Any]], run_id: str
) -> int:
    if not records:
        return 0

    column_list = ", ".join(JOB_COLUMNS)
    with connection.cursor() as cursor:
        cursor.execute(
            """
            CREATE TEMP TABLE conversion_job_events_staging (
                LIKE conversion_job_events INCLUDING DEFAULTS
            ) ON COMMIT DROP
            """
        )
        with cursor.copy(
            f"COPY conversion_job_events_staging ({column_list}) FROM STDIN"
        ) as copy:
            for record in records:
                copy.write_row(_job_row(record, run_id))

        assignments = ", ".join(
            f"{column} = EXCLUDED.{column}"
            for column in JOB_COLUMNS
            if column not in {"job_id", "event_timestamp"}
        )
        cursor.execute(
            f"""
            INSERT INTO conversion_job_events ({column_list})
            SELECT {column_list} FROM conversion_job_events_staging
            ON CONFLICT (job_id, event_timestamp) DO UPDATE SET {assignments},
                ingested_at = NOW()
            """
        )
        return cursor.rowcount


def _load_rejections(
    connection: psycopg.Connection,
    records: list[dict[str, Any]],
    run_id: str,
    source_file: str,
) -> int:
    with connection.cursor() as cursor:
        # Reconcile the file's current quarantine: a corrected row should not
        # leave a stale rejection behind after an idempotent rerun.
        cursor.execute(
            "DELETE FROM rejected_records WHERE source_file = %s", (source_file,)
        )
        if not records:
            return 0
        cursor.executemany(
            """
            INSERT INTO rejected_records (
                source_file, source_row, ingestion_run_id, error_messages, raw_record
            ) VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (source_file, source_row) DO UPDATE SET
                ingestion_run_id = EXCLUDED.ingestion_run_id,
                error_messages = EXCLUDED.error_messages,
                raw_record = EXCLUDED.raw_record,
                rejected_at = NOW()
            """,
            [
                (
                    record["source_file"],
                    record["source_row"],
                    run_id,
                    record["error_messages"],
                    Jsonb(record["raw_record"]),
                )
                for record in records
            ],
            returning=False,
        )
    return len(records)


def load_batch(manifest: dict[str, Any], dsn: str | None = None) -> dict[str, Any]:
    """Load one dispatcher atomically; reruns upsert the same natural keys."""
    jobs = _read_jsonl(manifest["transformed_path"])
    rejections = _read_jsonl(manifest["rejected_path"])
    run_id = manifest["run_id"]

    with psycopg.connect(dsn or database_dsn()) as connection, connection.transaction():
        loaded_jobs = _copy_jobs(connection, jobs, run_id)
        loaded_rejections = _load_rejections(
            connection, rejections, run_id, manifest["source_file"]
        )
        connection.execute(
            """
            INSERT INTO etl_file_runs (
                run_id, source_file, dispatcher_id, source_checksum,
                records_read, valid_records, rejected_records
            ) VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (run_id, source_file) DO UPDATE SET
                dispatcher_id = EXCLUDED.dispatcher_id,
                source_checksum = EXCLUDED.source_checksum,
                records_read = EXCLUDED.records_read,
                valid_records = EXCLUDED.valid_records,
                rejected_records = EXCLUDED.rejected_records,
                loaded_at = NOW()
            """,
            (
                run_id,
                manifest["source_file"],
                manifest["dispatcher_id"],
                manifest["source_checksum"],
                manifest["records_read"],
                manifest["valid_records"],
                manifest["rejected_records"],
            ),
        )

    result = dict(manifest)
    result.update(
        loaded_jobs=loaded_jobs,
        loaded_rejections=loaded_rejections,
        status="LOADED",
    )
    return result


def _refresh_metrics(connection: psycopg.Connection, run_id: str) -> None:
    """Execute controlled SQL statements separately in the caller's transaction.

    Psycopg uses server-side parameter binding; PostgreSQL does not allow a
    parameterized multi-statement prepared query. Only the first statement in
    this script needs the run ID, while the temp table shares the transaction.
    """
    script = REFRESH_SQL_PATH.read_text(encoding="utf-8")
    for statement in script.split(";"):
        if statement.strip():
            parameters = {"run_id": run_id} if "%(run_id)s" in statement else None
            connection.execute(statement, parameters)


def finish_run(
    run_id: str, expected_files: int = 0, dsn: str | None = None
) -> dict[str, Any]:
    """Refresh affected summaries and close the audit record.

    Airflow calls this with ALL_DONE so successful files remain useful when a
    different dispatcher fails.  The run is then marked PARTIAL for investigation.
    """
    with psycopg.connect(dsn or database_dsn()) as connection, connection.transaction():
        _refresh_metrics(connection, run_id)
        totals = connection.execute(
            """
            SELECT COUNT(*) AS loaded_files,
                   COALESCE(SUM(records_read), 0) AS records_read,
                   COALESCE(SUM(valid_records), 0) AS valid_records,
                   COALESCE(SUM(rejected_records), 0) AS rejected_records
            FROM etl_file_runs WHERE run_id = %s
            """,
            (run_id,),
        ).fetchone()
        loaded_files, records_read, valid_records, rejected_records = totals
        if expected_files == 0:
            status = "NO_DATA"
        elif loaded_files == expected_files:
            status = "COMPLETED"
        else:
            status = "PARTIAL"
        connection.execute(
            """
            UPDATE etl_runs SET
                status = %s,
                finished_at = NOW(),
                expected_files = %s,
                loaded_files = %s,
                records_read = %s,
                valid_records = %s,
                rejected_records = %s
            WHERE run_id = %s
            """,
            (
                status,
                expected_files,
                loaded_files,
                records_read,
                valid_records,
                rejected_records,
                run_id,
            ),
        )

    return {
        "run_id": run_id,
        "status": status,
        "expected_files": expected_files,
        "loaded_files": loaded_files,
        "records_read": records_read,
        "valid_records": valid_records,
        "rejected_records": rejected_records,
    }
