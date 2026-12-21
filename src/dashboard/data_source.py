"""Dual-source warehouse repository for the PLM Dispatcher Monitoring dashboard.

Supports live PostgreSQL (matching ``src/database/init/01_schema.sql``) with an
automatic local SQLite fallback built directly from ``data/demo`` or ``data/raw``
using the repository's existing ``etl.extract`` and ``etl.transform`` logic.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import sqlite3
import threading
import time
from contextlib import closing
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from dashboard.demo_seed import DEFAULT_DEMO_DIR, ensure_demo_dataset
from etl.extract import read_jsonl, validate_records
from etl.load import database_dsn
from etl.transform import transform_frame

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:  # pragma: no cover - optional when psycopg is unavailable
    psycopg = None
    dict_row = None

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_RAW_DIR = PROJECT_ROOT / "data" / "raw"
DEFAULT_CACHE_DIR = PROJECT_ROOT / "data" / "processed"

SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS _meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS conversion_job_events (
    job_id           TEXT NOT NULL,
    event_timestamp  TEXT NOT NULL,
    metric_date      TEXT NOT NULL,
    dispatcher_id    TEXT NOT NULL,
    region           TEXT NOT NULL,
    item_id          TEXT NOT NULL,
    product_line     TEXT NOT NULL,
    state            TEXT NOT NULL,
    duration_seconds REAL,
    queue_depth      INTEGER NOT NULL DEFAULT 0,
    file_size_mb     REAL,
    source_format    TEXT,
    target_format    TEXT,
    error_code       TEXT,
    error_message    TEXT,
    source_file      TEXT NOT NULL,
    source_row       INTEGER NOT NULL,
    ingestion_run_id TEXT NOT NULL,
    PRIMARY KEY (job_id, event_timestamp)
);

CREATE TABLE IF NOT EXISTS rejected_records (
    source_file      TEXT NOT NULL,
    source_row       INTEGER NOT NULL,
    ingestion_run_id TEXT NOT NULL,
    error_messages   TEXT NOT NULL,
    raw_record       TEXT,
    rejected_at      TEXT NOT NULL,
    PRIMARY KEY (source_file, source_row)
);

CREATE TABLE IF NOT EXISTS daily_dispatcher_metrics (
    metric_date          TEXT NOT NULL,
    dispatcher_id        TEXT NOT NULL,
    region               TEXT NOT NULL,
    total_jobs           INTEGER NOT NULL,
    completed_jobs       INTEGER NOT NULL,
    terminal_jobs        INTEGER NOT NULL,
    initial_jobs         INTEGER NOT NULL,
    translating_jobs     INTEGER NOT NULL,
    failure_rate_pct     REAL NOT NULL,
    initial_backlog_pct  REAL NOT NULL,
    throughput_per_hour  REAL NOT NULL,
    avg_duration_seconds REAL,
    p95_duration_seconds REAL,
    avg_queue_depth      REAL NOT NULL,
    max_queue_depth      INTEGER NOT NULL,
    has_duration_data    INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (metric_date, dispatcher_id)
);

CREATE TABLE IF NOT EXISTS daily_region_metrics (
    metric_date          TEXT NOT NULL,
    region               TEXT NOT NULL,
    dispatcher_count     INTEGER NOT NULL,
    total_jobs           INTEGER NOT NULL,
    completed_jobs       INTEGER NOT NULL,
    terminal_jobs        INTEGER NOT NULL,
    initial_jobs         INTEGER NOT NULL,
    translating_jobs     INTEGER NOT NULL,
    failure_rate_pct     REAL NOT NULL,
    throughput_per_hour  REAL NOT NULL,
    avg_duration_seconds REAL,
    max_queue_depth      INTEGER NOT NULL,
    PRIMARY KEY (metric_date, region)
);

CREATE TABLE IF NOT EXISTS daily_data_quality (
    metric_date        TEXT PRIMARY KEY,
    pipeline_runs      INTEGER NOT NULL,
    records_read       INTEGER NOT NULL,
    valid_records      INTEGER NOT NULL,
    rejected_records   INTEGER NOT NULL,
    rejection_rate_pct REAL NOT NULL,
    last_finished_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS error_breakdown (
    metric_date    TEXT NOT NULL,
    region         TEXT NOT NULL,
    dispatcher_id  TEXT NOT NULL,
    error_code     TEXT NOT NULL,
    error_count    INTEGER NOT NULL,
    PRIMARY KEY (metric_date, dispatcher_id, error_code)
);
"""


def _percentile_cont(values: list[float], percentile: float) -> float | None:
    """Linear-interpolation percentile matching PostgreSQL PERCENTILE_CONT."""
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(float(ordered[0]), 2)
    rank = (len(ordered) - 1) * percentile
    lower = math.floor(rank)
    upper = math.ceil(rank)
    if lower == upper:
        return round(float(ordered[lower]), 2)
    weight = rank - lower
    return round(float(ordered[lower] + (ordered[upper] - ordered[lower]) * weight), 2)


def classify_health(
    failure_rate_pct: float,
    initial_backlog_pct: float,
    max_queue_depth: int,
) -> tuple[str, str, str]:
    """Return (health_status, health_reason, status_detail) matching 01_schema.sql.

    ``health_reason`` mirrors the exact CASE expression in ``01_schema.sql``.
    ``status_detail`` adds explanatory wording when a WARNING comes from the
    5% failure or >=50 queue thresholds so operators never see a blank hint.
    """
    if failure_rate_pct >= 10 or max_queue_depth >= 100:
        status = "CRITICAL"
    elif failure_rate_pct >= 5 or initial_backlog_pct >= 15 or max_queue_depth >= 50:
        status = "WARNING"
    else:
        status = "HEALTHY"

    reasons: list[str] = []
    if failure_rate_pct >= 10:
        reasons.append("High terminal rate")
    if initial_backlog_pct >= 15:
        reasons.append("Initial-state backlog")
    if max_queue_depth >= 100:
        reasons.append("Queue depth threshold exceeded")
    health_reason = "; ".join(reasons)

    if health_reason:
        detail = health_reason
    elif status == "WARNING":
        extras: list[str] = []
        if failure_rate_pct >= 5:
            extras.append("Terminal rate >= 5%")
        if max_queue_depth >= 50:
            extras.append("Queue depth >= 50")
        detail = "; ".join(extras) or "Warning threshold reached"
    else:
        detail = "Within thresholds"

    return status, health_reason, detail


def _discover_all_jsonl(dataset_dir: Path) -> list[Path]:
    """Return all JSONL exports under dated partitions or flat root directory."""
    if not dataset_dir.exists():
        return []
    nested = sorted(p for p in dataset_dir.rglob("*.jsonl") if p.is_file())
    return nested


def _directory_fingerprint(files: list[Path]) -> str:
    hasher = hashlib.sha256()
    for path in files:
        stat = path.stat()
        hasher.update(
            f"{path.as_posix()}|{stat.st_size}|{stat.st_mtime_ns}\n".encode("utf-8")
        )
    return hasher.hexdigest()


def _safe_float(value: Any) -> float | None:
    if value is None:
        return None
    number = float(value)
    return None if math.isnan(number) else number


def _round_or_none(value: float | None, digits: int = 2) -> float | None:
    return None if value is None else round(float(value), digits)


def _compute_rollup_rows(
    valid_df: pd.DataFrame,
) -> tuple[list[tuple], list[tuple], list[tuple]]:
    """Compute dispatcher, region, and error rollups matching refresh_metrics.sql."""
    if valid_df.empty:
        return [], [], []

    dispatcher_rows: list[tuple] = []
    for (metric_date, dispatcher_id, region), group in valid_df.groupby(
        ["event_date", "dispatcher_id", "region"], sort=True
    ):
        total = int(len(group))
        completed = int((group["state"] == "COMPLETED").sum())
        terminal = int((group["state"] == "TERMINAL").sum())
        initial = int((group["state"] == "INITIAL").sum())
        translating = int((group["state"] == "TRANSLATING").sum())
        durations = group["duration_seconds"].dropna().astype(float).tolist()
        avg_dur = round(sum(durations) / len(durations), 2) if durations else None
        p95_dur = _percentile_cont(durations, 0.95)
        avg_q = round(float(group["queue_depth"].mean()), 2)
        max_q = int(group["queue_depth"].max())
        dispatcher_rows.append(
            (
                str(metric_date),
                str(dispatcher_id),
                str(region),
                total,
                completed,
                terminal,
                initial,
                translating,
                round(terminal * 100.0 / total, 2),
                round(initial * 100.0 / total, 2),
                round(completed / 24.0, 2),
                avg_dur,
                p95_dur,
                avg_q,
                max_q,
                1 if durations else 0,
            )
        )

    region_rows: list[tuple] = []
    for (metric_date, region), group in valid_df.groupby(
        ["event_date", "region"], sort=True
    ):
        total = int(len(group))
        completed = int((group["state"] == "COMPLETED").sum())
        terminal = int((group["state"] == "TERMINAL").sum())
        initial = int((group["state"] == "INITIAL").sum())
        translating = int((group["state"] == "TRANSLATING").sum())
        durations = group["duration_seconds"].dropna().astype(float).tolist()
        avg_dur = round(sum(durations) / len(durations), 2) if durations else None
        region_rows.append(
            (
                str(metric_date),
                str(region),
                int(group["dispatcher_id"].nunique()),
                total,
                completed,
                terminal,
                initial,
                translating,
                round(terminal * 100.0 / total, 2),
                round(completed / 24.0, 2),
                avg_dur,
                int(group["queue_depth"].max()),
            )
        )

    error_rows: list[tuple] = []
    term_df = valid_df[valid_df["state"] == "TERMINAL"]
    if not term_df.empty:
        for (metric_date, dispatcher_id, region, err_code), count in (
            term_df.groupby(
                ["event_date", "dispatcher_id", "region", "error_code"],
                dropna=False,
                sort=True,
            )
            .size()
            .items()
        ):
            code = str(err_code) if err_code else "UNSPECIFIED_ERROR"
            error_rows.append(
                (str(metric_date), str(region), str(dispatcher_id), code, int(count))
            )

    return dispatcher_rows, region_rows, error_rows


def _parse_date_from_path(path: Path, dataset_dir: Path) -> str | None:
    try:
        rel_parts = path.relative_to(dataset_dir).parts
    except ValueError:
        return None
    if rel_parts and len(rel_parts[0]) == 8 and rel_parts[0].isdigit():
        raw = rel_parts[0]
        return f"{raw[:4]}-{raw[4:6]}-{raw[6:8]}"
    if (
        len(rel_parts) >= 3
        and len(rel_parts[0]) == 4
        and len(rel_parts[1]) == 2
        and len(rel_parts[2]) == 2
        and all(part.isdigit() for part in rel_parts[:3])
    ):
        return f"{rel_parts[0]}-{rel_parts[1]}-{rel_parts[2]}"
    return None


def _source_label(path: Path, dataset_dir: Path) -> str:
    try:
        return path.relative_to(dataset_dir).as_posix()
    except ValueError:
        return path.name


class LocalSQLiteWarehouse:
    """SQLite mirror of the PostgreSQL warehouse built via the real ETL code."""

    def __init__(
        self,
        source_key: str,
        dataset_dir: Path,
        cache_dir: Path = DEFAULT_CACHE_DIR,
    ) -> None:
        self.source_key = source_key
        self.dataset_dir = dataset_dir
        self.cache_dir = cache_dir
        self.db_path = cache_dir / f"dashboard_{source_key}.sqlite"
        self._lock = threading.Lock()

    def ensure_ready(self, force_rebuild: bool = False) -> dict[str, Any]:
        files = _discover_all_jsonl(self.dataset_dir)
        fingerprint = _directory_fingerprint(files)

        with self._lock:
            if not force_rebuild and self.db_path.exists():
                try:
                    with closing(sqlite3.connect(self.db_path)) as conn:
                        row = conn.execute(
                            "SELECT value FROM _meta WHERE key = 'fingerprint'"
                        ).fetchone()
                        if row and row[0] == fingerprint:
                            return self._meta_dict(conn)
                except sqlite3.Error:
                    pass

            self._rebuild(files, fingerprint)
            with closing(sqlite3.connect(self.db_path)) as conn:
                return self._meta_dict(conn)

    def _meta_dict(self, conn: sqlite3.Connection) -> dict[str, Any]:
        rows = dict(conn.execute("SELECT key, value FROM _meta").fetchall())
        return rows

    def _rebuild(self, files: list[Path], fingerprint: str) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = self.db_path.with_suffix(".sqlite.tmp")
        if tmp_path.exists():
            tmp_path.unlink()

        now_iso = datetime.now(UTC).isoformat()
        run_id = f"sqlite-{self.source_key}-{datetime.now(UTC):%Y%m%dT%H%M%SZ}"

        all_valid: list[dict[str, Any]] = []
        all_rejected: list[dict[str, Any]] = []
        dq_by_date: dict[str, dict[str, int]] = {}

        for file_path in files:
            source_name = _source_label(file_path, self.dataset_dir)
            records, file_rejected = read_jsonl(file_path)
            # Re-tag source_file to preserve partition path uniqueness in quarantine.
            for rej in file_rejected:
                rej["source_file"] = source_name
            valid, invalid = validate_records(records, source_name)
            file_rejected.extend(invalid)

            file_date = _parse_date_from_path(file_path, self.dataset_dir)
            if not file_date and valid:
                file_date = valid[0]["timestamp"][:10]
            file_date = file_date or datetime.now(UTC).date().isoformat()

            bucket = dq_by_date.setdefault(
                file_date, {"read": 0, "valid": 0, "rejected": 0}
            )
            bucket["read"] += len(valid) + len(file_rejected)
            bucket["valid"] += len(valid)
            bucket["rejected"] += len(file_rejected)

            all_valid.extend(valid)
            all_rejected.extend(file_rejected)

        valid_df = (
            transform_frame(pd.DataFrame.from_records(all_valid), run_id)
            if all_valid
            else pd.DataFrame()
        )
        dispatcher_rows, region_rows, error_rows = _compute_rollup_rows(valid_df)

        has_duration = (
            bool(valid_df["duration_seconds"].notna().any())
            if not valid_df.empty and "duration_seconds" in valid_df.columns
            else False
        )
        has_queue = (
            bool((valid_df["queue_depth"] > 0).any())
            if not valid_df.empty and "queue_depth" in valid_df.columns
            else False
        )

        # Keep SQLite write lean: store full events only when helpful (<= 30k rows
        # keeps rebuild under ~1s); for 150k-row raw exports we still populate all
        # rollups, quarantine rows, and schema metadata cleanly without bloating disk.
        store_events = len(all_valid) <= 50_000

        conn = sqlite3.connect(tmp_path)
        try:
            conn.executescript(SQLITE_SCHEMA)
            if store_events and all_valid:
                event_rows = [
                    (
                        row["job_id"],
                        row["timestamp"],
                        row["timestamp"][:10],
                        row["dispatcher_id"],
                        row["region"],
                        row["item"],
                        row["product_line"],
                        row["state"],
                        row["duration_seconds"],
                        int(row["queue_depth"] or 0),
                        row["file_size_mb"],
                        row["source_format"],
                        row["target_format"],
                        row["error_code"],
                        row["error_message"],
                        row["source_file"],
                        int(row["source_row"]),
                        run_id,
                    )
                    for row in all_valid
                ]
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO conversion_job_events VALUES (
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                    )
                    """,
                    event_rows,
                )

            if all_rejected:
                rej_rows = [
                    (
                        rej["source_file"],
                        int(rej["source_row"]),
                        run_id,
                        rej["error_messages"],
                        json.dumps(rej["raw_record"], ensure_ascii=False, default=str),
                        now_iso,
                    )
                    for rej in all_rejected
                ]
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO rejected_records VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    rej_rows,
                )

            if dispatcher_rows:
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO daily_dispatcher_metrics VALUES (
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                    )
                    """,
                    dispatcher_rows,
                )

            if region_rows:
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO daily_region_metrics VALUES (
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                    )
                    """,
                    region_rows,
                )

            if error_rows:
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO error_breakdown VALUES (?, ?, ?, ?, ?)
                    """,
                    error_rows,
                )

            dq_rows = [
                (
                    m_date,
                    1,
                    stats["read"],
                    stats["valid"],
                    stats["rejected"],
                    round(stats["rejected"] * 100.0 / stats["read"], 2)
                    if stats["read"]
                    else 0.0,
                    now_iso,
                )
                for m_date, stats in sorted(dq_by_date.items())
            ]
            if dq_rows:
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO daily_data_quality VALUES (
                        ?, ?, ?, ?, ?, ?, ?
                    )
                    """,
                    dq_rows,
                )

            schema_label = (
                "17-field rich export" if has_duration else "7-field legacy export"
            )
            meta = [
                ("fingerprint", fingerprint),
                ("run_id", run_id),
                ("built_at", now_iso),
                ("files_count", str(len(files))),
                ("valid_count", str(len(all_valid))),
                ("rejected_count", str(len(all_rejected))),
                ("has_duration_data", "1" if has_duration else "0"),
                ("has_queue_data", "1" if has_queue else "0"),
                ("schema_format", schema_label),
                ("source_dir", str(self.dataset_dir)),
            ]
            conn.executemany("INSERT OR REPLACE INTO _meta VALUES (?, ?)", meta)
            conn.commit()
        finally:
            conn.close()

        tmp_path.replace(self.db_path)

    def _connect(self):
        self.ensure_ready()
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return closing(conn)

    def get_metadata(self) -> dict[str, Any]:
        meta = self.ensure_ready()
        with self._connect() as conn:
            dates = [
                r[0]
                for r in conn.execute(
                    "SELECT DISTINCT metric_date FROM daily_dispatcher_metrics ORDER BY metric_date"
                ).fetchall()
            ]
            regions = [
                r[0]
                for r in conn.execute(
                    "SELECT DISTINCT region FROM daily_dispatcher_metrics ORDER BY region"
                ).fetchall()
            ]
        return {
            "source_key": self.source_key,
            "backend": "sqlite",
            "backend_label": "Local SQLite Fallback",
            "dataset_label": f"data/{self.source_key}",
            "synthetic": True,
            "schema_format": meta.get("schema_format", "unknown"),
            "has_duration_data": meta.get("has_duration_data") == "1",
            "has_queue_data": meta.get("has_queue_data") == "1",
            "files_count": int(meta.get("files_count", 0)),
            "valid_count": int(meta.get("valid_count", 0)),
            "rejected_count": int(meta.get("rejected_count", 0)),
            "run_id": meta.get("run_id", ""),
            "built_at": meta.get("built_at", ""),
            "available_dates": dates,
            "min_date": dates[0] if dates else "",
            "max_date": dates[-1] if dates else "",
            "available_regions": regions,
        }

    def fetch_dispatcher_metrics(
        self,
        start_date: str | None = None,
        end_date: str | None = None,
        region: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if start_date:
            clauses.append("metric_date >= ?")
            params.append(start_date)
        if end_date:
            clauses.append("metric_date <= ?")
            params.append(end_date)
        if region:
            clauses.append("region = ?")
            params.append(region)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT * FROM daily_dispatcher_metrics
            {where}
            ORDER BY metric_date, dispatcher_id
        """
        with self._connect() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def fetch_data_quality(
        self,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if start_date:
            clauses.append("metric_date >= ?")
            params.append(start_date)
        if end_date:
            clauses.append("metric_date <= ?")
            params.append(end_date)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT * FROM daily_data_quality
            {where}
            ORDER BY metric_date
        """
        with self._connect() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def fetch_rejected_records(
        self,
        query: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        sql = """
            SELECT source_file, source_row, ingestion_run_id, error_messages, raw_record, rejected_at
            FROM rejected_records
        """
        params: list[Any] = []
        if query:
            sql += " WHERE source_file LIKE ? OR error_messages LIKE ? OR raw_record LIKE ?"
            needle = f"%{query}%"
            params.extend([needle, needle, needle])
        sql += " ORDER BY rejected_at DESC, source_file, source_row LIMIT ?"
        params.append(limit)
        with self._connect() as conn:
            rows = []
            for r in conn.execute(sql, params).fetchall():
                item = dict(r)
                raw = item.get("raw_record")
                try:
                    item["raw_parsed"] = json.loads(raw) if isinstance(raw, str) else raw
                except json.JSONDecodeError:
                    item["raw_parsed"] = raw
                rows.append(item)
            return rows

    def fetch_error_breakdown(
        self,
        start_date: str | None = None,
        end_date: str | None = None,
        region: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if start_date:
            clauses.append("metric_date >= ?")
            params.append(start_date)
        if end_date:
            clauses.append("metric_date <= ?")
            params.append(end_date)
        if region:
            clauses.append("region = ?")
            params.append(region)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT error_code, SUM(error_count) AS error_count
            FROM error_breakdown
            {where}
            GROUP BY error_code
            ORDER BY error_count DESC, error_code
        """
        with self._connect() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]


class PostgresWarehouse:
    """Direct PostgreSQL reader against the warehouse schema in 01_schema.sql."""

    def __init__(self, dsn: str | None = None) -> None:
        self.dsn = dsn or database_dsn()
        self.source_key = "postgres"

    def is_available(self, timeout_seconds: int = 2) -> bool:
        if psycopg is None:
            return False
        try:
            with psycopg.connect(self.dsn, connect_timeout=timeout_seconds) as conn:
                conn.execute("SELECT 1 FROM daily_dispatcher_metrics LIMIT 1")
            return True
        except Exception:
            return False

    def _connect(self):
        return psycopg.connect(self.dsn, connect_timeout=3, row_factory=dict_row)

    def get_metadata(self) -> dict[str, Any]:
        with self._connect() as conn:
            dates = [
                str(r["metric_date"])
                for r in conn.execute(
                    "SELECT DISTINCT metric_date FROM daily_dispatcher_metrics ORDER BY metric_date"
                ).fetchall()
            ]
            regions = [
                r["region"]
                for r in conn.execute(
                    "SELECT DISTINCT region FROM daily_dispatcher_metrics ORDER BY region"
                ).fetchall()
            ]
            counts = conn.execute(
                """
                SELECT
                    COALESCE(SUM(total_jobs), 0) AS valid_count,
                    COUNT(DISTINCT dispatcher_id) AS dispatcher_count,
                    COUNT(*) FILTER (WHERE avg_duration_seconds IS NOT NULL) AS duration_rows,
                    COUNT(*) FILTER (WHERE max_queue_depth > 0) AS queue_rows
                FROM daily_dispatcher_metrics
                """
            ).fetchone()
            rej_count = conn.execute(
                "SELECT COUNT(*) AS cnt FROM rejected_records"
            ).fetchone()["cnt"]
            run_row = conn.execute(
                """
                SELECT run_id, finished_at
                FROM etl_runs
                ORDER BY started_at DESC
                LIMIT 1
                """
            ).fetchone()
        has_duration = int(counts["duration_rows"] or 0) > 0
        has_queue = int(counts["queue_rows"] or 0) > 0
        return {
            "source_key": "postgres",
            "backend": "postgres",
            "backend_label": "Live PostgreSQL",
            "dataset_label": "plm_monitoring",
            "synthetic": True,
            "schema_format": (
                "17-field rich export" if has_duration else "7-field legacy export"
            ),
            "has_duration_data": has_duration,
            "has_queue_data": has_queue,
            "files_count": int(counts["dispatcher_count"] or 0),
            "valid_count": int(counts["valid_count"] or 0),
            "rejected_count": int(rej_count or 0),
            "run_id": str(run_row["run_id"]) if run_row else "",
            "built_at": str(run_row["finished_at"]) if run_row and run_row["finished_at"] else "",
            "available_dates": dates,
            "min_date": dates[0] if dates else "",
            "max_date": dates[-1] if dates else "",
            "available_regions": regions,
        }

    def fetch_dispatcher_metrics(
        self,
        start_date: str | None = None,
        end_date: str | None = None,
        region: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if start_date:
            clauses.append("metric_date >= %s")
            params.append(start_date)
        if end_date:
            clauses.append("metric_date <= %s")
            params.append(end_date)
        if region:
            clauses.append("region = %s")
            params.append(region)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT * FROM daily_dispatcher_metrics
            {where}
            ORDER BY metric_date, dispatcher_id
        """
        with self._connect() as conn:
            rows = []
            for row in conn.execute(sql, params).fetchall():
                item = dict(row)
                item["metric_date"] = str(item["metric_date"])
                for key in (
                    "failure_rate_pct",
                    "initial_backlog_pct",
                    "throughput_per_hour",
                    "avg_duration_seconds",
                    "p95_duration_seconds",
                    "avg_queue_depth",
                ):
                    item[key] = _safe_float(item.get(key))
                item["has_duration_data"] = item["avg_duration_seconds"] is not None
                rows.append(item)
            return rows

    def fetch_data_quality(
        self,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if start_date:
            clauses.append("metric_date >= %s")
            params.append(start_date)
        if end_date:
            clauses.append("metric_date <= %s")
            params.append(end_date)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM daily_data_quality {where} ORDER BY metric_date"
        with self._connect() as conn:
            rows = []
            for row in conn.execute(sql, params).fetchall():
                item = dict(row)
                item["metric_date"] = str(item["metric_date"])
                item["records_read"] = int(item["records_read"] or 0)
                item["valid_records"] = int(item["valid_records"] or 0)
                item["rejected_records"] = int(item["rejected_records"] or 0)
                item["rejection_rate_pct"] = _safe_float(item["rejection_rate_pct"]) or 0.0
                item["last_finished_at"] = str(item["last_finished_at"] or "")
                rows.append(item)
            return rows

    def fetch_rejected_records(
        self,
        query: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        sql = """
            SELECT source_file, source_row, ingestion_run_id, error_messages, raw_record, rejected_at
            FROM rejected_records
        """
        params: list[Any] = []
        if query:
            sql += " WHERE source_file ILIKE %s OR error_messages ILIKE %s OR raw_record::text ILIKE %s"
            needle = f"%{query}%"
            params.extend([needle, needle, needle])
        sql += " ORDER BY rejected_at DESC, source_file, source_row LIMIT %s"
        params.append(limit)
        with self._connect() as conn:
            rows = []
            for row in conn.execute(sql, params).fetchall():
                item = dict(row)
                item["rejected_at"] = str(item["rejected_at"])
                item["raw_parsed"] = item["raw_record"]
                item["raw_record"] = json.dumps(
                    item["raw_record"], ensure_ascii=False, default=str
                )
                rows.append(item)
            return rows

    def fetch_error_breakdown(
        self,
        start_date: str | None = None,
        end_date: str | None = None,
        region: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses = ["state = 'TERMINAL'"]
        params: list[Any] = []
        if start_date:
            clauses.append("CAST(event_timestamp AT TIME ZONE 'UTC' AS DATE) >= %s")
            params.append(start_date)
        if end_date:
            clauses.append("CAST(event_timestamp AT TIME ZONE 'UTC' AS DATE) <= %s")
            params.append(end_date)
        if region:
            clauses.append("region = %s")
            params.append(region)
        sql = f"""
            SELECT COALESCE(error_code, 'UNSPECIFIED_ERROR') AS error_code,
                   COUNT(*) AS error_count
            FROM conversion_job_events
            WHERE {' AND '.join(clauses)}
            GROUP BY 1
            ORDER BY error_count DESC, error_code
        """
        with self._connect() as conn:
            return [
                {"error_code": r["error_code"], "error_count": int(r["error_count"])}
                for r in conn.execute(sql, params).fetchall()
            ]


def _normalize_date(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value.strip()).isoformat()
    except ValueError:
        return None


def _station_code(dispatcher_id: str) -> str:
    return dispatcher_id.replace("dispatcher-", "", 1)


def _continent_group(region: str) -> str:
    if region.startswith("us-"):
        return "US"
    if region.startswith("europe-"):
        return "EU"
    if region.startswith("asia-"):
        return "AS"
    if region.startswith("brazil-"):
        return "BR"
    return "OTHER"


def _build_latest_health(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Mirror ``latest_dispatcher_health`` view: latest metric_date per dispatcher."""
    latest_by_dispatcher: dict[str, dict[str, Any]] = {}
    for row in rows:
        disp = row["dispatcher_id"]
        prev = latest_by_dispatcher.get(disp)
        if prev is None or row["metric_date"] >= prev["metric_date"]:
            latest_by_dispatcher[disp] = dict(row)

    order = {"CRITICAL": 1, "WARNING": 2, "HEALTHY": 3}
    items: list[dict[str, Any]] = []
    for row in latest_by_dispatcher.values():
        status, reason, detail = classify_health(
            float(row["failure_rate_pct"]),
            float(row["initial_backlog_pct"]),
            int(row["max_queue_depth"]),
        )
        items.append(
            {
                **row,
                "station_code": _station_code(row["dispatcher_id"]),
                "continent": _continent_group(row["region"]),
                "health_status": status,
                "health_reason": reason,
                "status_detail": detail,
            }
        )
    items.sort(
        key=lambda r: (
            order[r["health_status"]],
            -float(r["failure_rate_pct"]),
            -float(r["initial_backlog_pct"]),
            r["dispatcher_id"],
        )
    )
    return items


class DataSourceManager:
    """Resolves active warehouse source and builds Power BI-equivalent payloads."""

    def __init__(
        self,
        *,
        demo_dir: Path = DEFAULT_DEMO_DIR,
        raw_dir: Path = DEFAULT_RAW_DIR,
        cache_dir: Path = DEFAULT_CACHE_DIR,
        dsn: str | None = None,
        auto_seed_demo: bool = True,
    ) -> None:
        self.demo_dir = Path(demo_dir)
        self.raw_dir = Path(raw_dir)
        self.cache_dir = Path(cache_dir)
        if auto_seed_demo:
            ensure_demo_dataset(self.demo_dir)
        self.postgres = PostgresWarehouse(dsn)
        self.sqlite_demo = LocalSQLiteWarehouse("demo", self.demo_dir, self.cache_dir)
        self.sqlite_raw = LocalSQLiteWarehouse("raw", self.raw_dir, self.cache_dir)
        self._pg_probe_at = 0.0
        self._pg_available = False

    def postgres_available(self, force_probe: bool = False) -> bool:
        now = time.monotonic()
        if force_probe or (now - self._pg_probe_at) > 15.0:
            self._pg_available = self.postgres.is_available(timeout_seconds=1)
            self._pg_probe_at = now
        return self._pg_available

    def available_sources(self) -> list[dict[str, Any]]:
        pg_up = self.postgres_available()
        has_raw = bool(_discover_all_jsonl(self.raw_dir))
        has_demo = bool(_discover_all_jsonl(self.demo_dir))
        sources = [
            {
                "key": "postgres",
                "label": "PostgreSQL (live)",
                "available": pg_up,
                "note": "localhost:5433/plm_monitoring" if pg_up else "Offline",
            },
            {
                "key": "demo",
                "label": "Demo (7-day rich)",
                "available": has_demo,
                "note": "data/demo · 17 fields",
            },
        ]
        if has_raw:
            sources.append(
                {
                    "key": "raw",
                    "label": "Raw (legacy 7-field)",
                    "available": True,
                    "note": "data/raw · 150k rows",
                }
            )
        return sources

    def resolve_warehouse(self, requested: str | None = None):
        req = (requested or "auto").strip().lower()
        if req == "postgres":
            if self.postgres_available(force_probe=True):
                return self.postgres, "postgres", None
            return (
                self.sqlite_demo,
                "demo",
                "PostgreSQL is offline; showing local SQLite demo dataset instead.",
            )
        if req == "raw" and _discover_all_jsonl(self.raw_dir):
            return self.sqlite_raw, "raw", None
        if req == "demo":
            return self.sqlite_demo, "demo", None
        # Auto mode: prefer live PostgreSQL when reachable, otherwise local demo.
        if self.postgres_available():
            return self.postgres, "postgres", None
        if _discover_all_jsonl(self.demo_dir):
            return self.sqlite_demo, "demo", None
        return self.sqlite_raw, "raw", None

    def build_overview(
        self,
        *,
        source: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        region: str | None = None,
    ) -> dict[str, Any]:
        warehouse, active_key, notice = self.resolve_warehouse(source)
        meta = warehouse.get_metadata()
        start = _normalize_date(start_date)
        end = _normalize_date(end_date)
        reg = region.strip() if region and region.strip() not in {"", "all"} else None

        rows = warehouse.fetch_dispatcher_metrics(start, end, reg)
        # Station strip always shows all 10 dispatchers in the selected date window
        # so reviewers can click to switch regions effortlessly.
        strip_rows = (
            warehouse.fetch_dispatcher_metrics(start, end, None) if reg else rows
        )
        station_strip = _build_latest_health(strip_rows)
        station_strip_alpha = sorted(
            station_strip, key=lambda r: ({"US": 1, "EU": 2, "AS": 3, "BR": 4}.get(r["continent"], 5), r["dispatcher_id"])
        )

        total_jobs = sum(int(r["total_jobs"]) for r in rows)
        completed_jobs = sum(int(r["completed_jobs"]) for r in rows)
        terminal_jobs = sum(int(r["terminal_jobs"]) for r in rows)
        initial_jobs = sum(int(r["initial_jobs"]) for r in rows)
        translating_jobs = sum(int(r["translating_jobs"]) for r in rows)
        distinct_dates = len({r["metric_date"] for r in rows})
        reconciliation_diff = sum(
            int(r["total_jobs"])
            - (
                int(r["completed_jobs"])
                + int(r["terminal_jobs"])
                + int(r["initial_jobs"])
                + int(r["translating_jobs"])
            )
            for r in rows
        )

        failure_rate_pct = (
            round(terminal_jobs * 100.0 / total_jobs, 2) if total_jobs else 0.0
        )
        initial_backlog_pct = (
            round(initial_jobs * 100.0 / total_jobs, 2) if total_jobs else 0.0
        )
        throughput_per_hour = (
            round(completed_jobs / (distinct_dates * 24), 2) if distinct_dates else 0.0
        )

        # Daily series
        daily_map: dict[str, dict[str, Any]] = {}
        for row in rows:
            d = row["metric_date"]
            b = daily_map.setdefault(
                d,
                {
                    "metric_date": d,
                    "total_jobs": 0,
                    "completed_jobs": 0,
                    "terminal_jobs": 0,
                    "initial_jobs": 0,
                    "translating_jobs": 0,
                },
            )
            b["total_jobs"] += int(row["total_jobs"])
            b["completed_jobs"] += int(row["completed_jobs"])
            b["terminal_jobs"] += int(row["terminal_jobs"])
            b["initial_jobs"] += int(row["initial_jobs"])
            b["translating_jobs"] += int(row["translating_jobs"])

        daily_series: list[dict[str, Any]] = []
        for d in sorted(daily_map):
            b = daily_map[d]
            tot = b["total_jobs"]
            b["failure_rate_pct"] = round(b["terminal_jobs"] * 100.0 / tot, 2) if tot else 0.0
            b["initial_backlog_pct"] = round(b["initial_jobs"] * 100.0 / tot, 2) if tot else 0.0
            b["throughput_per_hour"] = round(b["completed_jobs"] / 24.0, 2)
            daily_series.append(b)

        # Regional summary (recomputed from summed counts, never averaged %)
        reg_map: dict[str, dict[str, Any]] = {}
        for row in rows:
            rg = row["region"]
            b = reg_map.setdefault(
                rg,
                {
                    "region": rg,
                    "dispatchers": set(),
                    "dates": set(),
                    "total_jobs": 0,
                    "completed_jobs": 0,
                    "terminal_jobs": 0,
                    "initial_jobs": 0,
                    "translating_jobs": 0,
                    "max_queue_depth": 0,
                    "durations": [],
                },
            )
            b["dispatchers"].add(row["dispatcher_id"])
            b["dates"].add(row["metric_date"])
            b["total_jobs"] += int(row["total_jobs"])
            b["completed_jobs"] += int(row["completed_jobs"])
            b["terminal_jobs"] += int(row["terminal_jobs"])
            b["initial_jobs"] += int(row["initial_jobs"])
            b["translating_jobs"] += int(row["translating_jobs"])
            b["max_queue_depth"] = max(b["max_queue_depth"], int(row["max_queue_depth"]))
            if row.get("avg_duration_seconds") is not None:
                b["durations"].append(float(row["avg_duration_seconds"]))

        regional_summary: list[dict[str, Any]] = []
        for rg, b in reg_map.items():
            tot = b["total_jobs"]
            days = len(b["dates"]) or 1
            fail_pct = round(b["terminal_jobs"] * 100.0 / tot, 2) if tot else 0.0
            init_pct = round(b["initial_jobs"] * 100.0 / tot, 2) if tot else 0.0
            status, reason, detail = classify_health(
                fail_pct, init_pct, b["max_queue_depth"]
            )
            regional_summary.append(
                {
                    "region": rg,
                    "continent": _continent_group(rg),
                    "dispatcher_count": len(b["dispatchers"]),
                    "total_jobs": tot,
                    "completed_jobs": b["completed_jobs"],
                    "terminal_jobs": b["terminal_jobs"],
                    "initial_jobs": b["initial_jobs"],
                    "translating_jobs": b["translating_jobs"],
                    "failure_rate_pct": fail_pct,
                    "initial_backlog_pct": init_pct,
                    "completed_pct": round(b["completed_jobs"] * 100.0 / tot, 2) if tot else 0.0,
                    "translating_pct": round(b["translating_jobs"] * 100.0 / tot, 2) if tot else 0.0,
                    "throughput_per_hour": round(b["completed_jobs"] / (days * 24), 2),
                    "avg_duration_seconds": _round_or_none(
                        sum(b["durations"]) / len(b["durations"]) if b["durations"] else None
                    ),
                    "max_queue_depth": b["max_queue_depth"],
                    "health_status": status,
                    "health_reason": reason,
                    "status_detail": detail,
                }
            )
        regional_summary.sort(key=lambda r: (-r["failure_rate_pct"], -r["initial_backlog_pct"], r["region"]))

        health_counts = {
            "CRITICAL": sum(1 for s in station_strip if s["health_status"] == "CRITICAL"),
            "WARNING": sum(1 for s in station_strip if s["health_status"] == "WARNING"),
            "HEALTHY": sum(1 for s in station_strip if s["health_status"] == "HEALTHY"),
        }

        return {
            "meta": meta,
            "active_source": active_key,
            "sources": self.available_sources(),
            "notice": notice,
            "filters": {
                "start_date": start or meta["min_date"],
                "end_date": end or meta["max_date"],
                "region": reg or "all",
            },
            "kpis": {
                "total_jobs": total_jobs,
                "completed_jobs": completed_jobs,
                "terminal_jobs": terminal_jobs,
                "initial_jobs": initial_jobs,
                "translating_jobs": translating_jobs,
                "failure_rate_pct": failure_rate_pct,
                "initial_backlog_pct": initial_backlog_pct,
                "completion_rate_pct": round(completed_jobs * 100.0 / total_jobs, 2) if total_jobs else 0.0,
                "throughput_per_hour": throughput_per_hour,
                "distinct_dates": distinct_dates,
                "dispatcher_count": len({r["dispatcher_id"] for r in rows}),
                "reconciliation_diff": reconciliation_diff,
                "reconciled": reconciliation_diff == 0,
            },
            "health_counts": health_counts,
            "station_strip": station_strip_alpha,
            "daily_series": daily_series,
            "regional_summary": regional_summary,
        }

    def build_health(
        self,
        *,
        source: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        region: str | None = None,
    ) -> dict[str, Any]:
        warehouse, active_key, notice = self.resolve_warehouse(source)
        meta = warehouse.get_metadata()
        start = _normalize_date(start_date)
        end = _normalize_date(end_date)
        reg = region.strip() if region and region.strip() not in {"", "all"} else None

        rows = warehouse.fetch_dispatcher_metrics(start, end, reg)
        strip_rows = (
            warehouse.fetch_dispatcher_metrics(start, end, None) if reg else rows
        )
        station_strip = sorted(
            _build_latest_health(strip_rows),
            key=lambda r: ({"US": 1, "EU": 2, "AS": 3, "BR": 4}.get(r["continent"], 5), r["dispatcher_id"]),
        )
        latest_health = _build_latest_health(rows)
        error_breakdown = warehouse.fetch_error_breakdown(start, end, reg)

        # Period totals per dispatcher (for trend context + terminal ranking bar)
        by_disp: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            by_disp.setdefault(row["dispatcher_id"], []).append(row)

        dispatcher_period_rows: list[dict[str, Any]] = []
        for disp_id, d_rows in by_disp.items():
            tot = sum(int(r["total_jobs"]) for r in d_rows)
            term = sum(int(r["terminal_jobs"]) for r in d_rows)
            comp = sum(int(r["completed_jobs"]) for r in d_rows)
            init = sum(int(r["initial_jobs"]) for r in d_rows)
            trans = sum(int(r["translating_jobs"]) for r in d_rows)
            max_q = max(int(r["max_queue_depth"]) for r in d_rows)
            avg_q = round(
                sum(float(r["avg_queue_depth"]) for r in d_rows) / len(d_rows), 2
            )
            durs = [
                float(r["avg_duration_seconds"])
                for r in d_rows
                if r.get("avg_duration_seconds") is not None
            ]
            p95s = [
                float(r["p95_duration_seconds"])
                for r in d_rows
                if r.get("p95_duration_seconds") is not None
            ]
            fail_pct = round(term * 100.0 / tot, 2) if tot else 0.0
            init_pct = round(init * 100.0 / tot, 2) if tot else 0.0
            status, reason, detail = classify_health(fail_pct, init_pct, max_q)
            dispatcher_period_rows.append(
                {
                    "dispatcher_id": disp_id,
                    "station_code": _station_code(disp_id),
                    "region": d_rows[-1]["region"],
                    "health_status": status,
                    "health_reason": reason,
                    "status_detail": detail,
                    "total_jobs": tot,
                    "completed_jobs": comp,
                    "terminal_jobs": term,
                    "initial_jobs": init,
                    "translating_jobs": trans,
                    "failure_rate_pct": fail_pct,
                    "initial_backlog_pct": init_pct,
                    "avg_queue_depth": avg_q,
                    "max_queue_depth": max_q,
                    "avg_duration_seconds": _round_or_none(
                        sum(durs) / len(durs) if durs else None
                    ),
                    "p95_duration_seconds": _round_or_none(max(p95s) if p95s else None),
                    "daily": [
                        {
                            "metric_date": r["metric_date"],
                            "failure_rate_pct": float(r["failure_rate_pct"]),
                            "initial_backlog_pct": float(r["initial_backlog_pct"]),
                            "terminal_jobs": int(r["terminal_jobs"]),
                            "total_jobs": int(r["total_jobs"]),
                        }
                        for r in d_rows
                    ],
                }
            )
        dispatcher_period_rows.sort(
            key=lambda r: (-r["terminal_jobs"], -r["failure_rate_pct"], r["dispatcher_id"])
        )

        # Scatter points match Power BI spec: X=avg queue depth, Y=avg duration, size=total jobs
        scatter_points = [
            {
                "dispatcher_id": r["dispatcher_id"],
                "station_code": r["station_code"],
                "region": r["region"],
                "health_status": r["health_status"],
                "avg_queue_depth": r["avg_queue_depth"],
                "avg_duration_seconds": r["avg_duration_seconds"],
                "total_jobs": r["total_jobs"],
                "failure_rate_pct": r["failure_rate_pct"],
                "initial_backlog_pct": r["initial_backlog_pct"],
            }
            for r in dispatcher_period_rows
        ]

        avg_queues = [float(r["avg_queue_depth"]) for r in rows]
        avg_durs = [
            float(r["avg_duration_seconds"])
            for r in rows
            if r.get("avg_duration_seconds") is not None
        ]
        peak_p95s = [
            float(r["p95_duration_seconds"])
            for r in rows
            if r.get("p95_duration_seconds") is not None
        ]

        health_counts = {
            "CRITICAL": sum(1 for r in latest_health if r["health_status"] == "CRITICAL"),
            "WARNING": sum(1 for r in latest_health if r["health_status"] == "WARNING"),
            "HEALTHY": sum(1 for r in latest_health if r["health_status"] == "HEALTHY"),
        }

        return {
            "meta": meta,
            "active_source": active_key,
            "sources": self.available_sources(),
            "notice": notice,
            "filters": {
                "start_date": start or meta["min_date"],
                "end_date": end or meta["max_date"],
                "region": reg or "all",
            },
            "kpis": {
                "critical_count": health_counts["CRITICAL"],
                "warning_count": health_counts["WARNING"],
                "healthy_count": health_counts["HEALTHY"],
                "avg_queue_depth": round(sum(avg_queues) / len(avg_queues), 2)
                if avg_queues
                else 0.0,
                "max_queue_depth": max(
                    (int(r["max_queue_depth"]) for r in rows), default=0
                ),
                "avg_duration_seconds": _round_or_none(
                    sum(avg_durs) / len(avg_durs) if avg_durs else None
                ),
                "peak_p95_duration_seconds": _round_or_none(
                    max(peak_p95s) if peak_p95s else None
                ),
            },
            "health_counts": {
                "CRITICAL": sum(1 for s in station_strip if s["health_status"] == "CRITICAL"),
                "WARNING": sum(1 for s in station_strip if s["health_status"] == "WARNING"),
                "HEALTHY": sum(1 for s in station_strip if s["health_status"] == "HEALTHY"),
            },
            "station_strip": station_strip,
            "latest_health": latest_health,
            "terminal_ranking": dispatcher_period_rows,
            "scatter_points": scatter_points,
            "error_breakdown": error_breakdown,
        }

    def build_quality(
        self,
        *,
        source: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        query: str | None = None,
    ) -> dict[str, Any]:
        warehouse, active_key, notice = self.resolve_warehouse(source)
        meta = warehouse.get_metadata()
        start = _normalize_date(start_date)
        end = _normalize_date(end_date)

        dq_rows = warehouse.fetch_data_quality(start, end)
        rejected_rows = warehouse.fetch_rejected_records(query=query, limit=250)

        # Also fetch overview reconciliation numbers for the same date window.
        job_rows = warehouse.fetch_dispatcher_metrics(start, end, None)
        loaded_total_jobs = sum(int(r["total_jobs"]) for r in job_rows)
        reconciliation_diff = sum(
            int(r["total_jobs"])
            - (
                int(r["completed_jobs"])
                + int(r["terminal_jobs"])
                + int(r["initial_jobs"])
                + int(r["translating_jobs"])
            )
            for r in job_rows
        )

        records_read = sum(int(r["records_read"]) for r in dq_rows)
        valid_records = sum(int(r["valid_records"]) for r in dq_rows)
        rejected_records = sum(int(r["rejected_records"]) for r in dq_rows)
        rejection_rate_pct = (
            round(rejected_records * 100.0 / records_read, 2) if records_read else 0.0
        )

        # Aggregate rejection reasons for quick triage.
        reason_counts: dict[str, int] = {}
        for rej in rejected_rows:
            for part in str(rej["error_messages"]).split(";"):
                label = part.strip()
                if label:
                    reason_counts[label] = reason_counts.get(label, 0) + 1
        top_reasons = [
            {"reason": k, "count": v}
            for k, v in sorted(reason_counts.items(), key=lambda x: (-x[1], x[0]))[:8]
        ]

        strip = _build_latest_health(job_rows)
        health_counts = {
            "CRITICAL": sum(1 for s in strip if s["health_status"] == "CRITICAL"),
            "WARNING": sum(1 for s in strip if s["health_status"] == "WARNING"),
            "HEALTHY": sum(1 for s in strip if s["health_status"] == "HEALTHY"),
        }

        return {
            "meta": meta,
            "active_source": active_key,
            "sources": self.available_sources(),
            "notice": notice,
            "filters": {
                "start_date": start or meta["min_date"],
                "end_date": end or meta["max_date"],
                "query": query or "",
            },
            "kpis": {
                "records_read": records_read,
                "valid_records": valid_records,
                "rejected_records": rejected_records,
                "rejection_rate_pct": rejection_rate_pct,
                "loaded_job_events": loaded_total_jobs,
                "reconciliation_diff": reconciliation_diff,
                "reconciled": reconciliation_diff == 0,
                "rejected_excluded_ok": (
                    loaded_total_jobs == valid_records
                    if dq_rows and records_read == valid_records + rejected_records
                    else reconciliation_diff == 0
                ),
            },
            "health_counts": health_counts,
            "daily_quality": dq_rows,
            "rejected_records": rejected_rows,
            "top_reasons": top_reasons,
        }

    def refresh_source(self, source: str | None = None) -> dict[str, Any]:
        req = (source or "demo").strip().lower()
        if req == "raw" and _discover_all_jsonl(self.raw_dir):
            meta = self.sqlite_raw.ensure_ready(force_rebuild=True)
            return {"source": "raw", "status": "rebuilt", "meta": meta}
        if req == "postgres":
            pg_up = self.postgres_available(force_probe=True)
            return {
                "source": "postgres",
                "status": "live" if pg_up else "offline",
                "available": pg_up,
            }
        meta = self.sqlite_demo.ensure_ready(force_rebuild=True)
        return {"source": "demo", "status": "rebuilt", "meta": meta}
