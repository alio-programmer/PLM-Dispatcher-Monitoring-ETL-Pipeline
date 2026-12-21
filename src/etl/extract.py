"""JSONL extraction and row-level data-quality validation."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Iterable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

REQUIRED_FIELDS = (
    "job_id",
    "dispatcher_id",
    "region",
    "item",
    "product_line",
    "state",
    "timestamp",
)
OPTIONAL_TEXT_FIELDS = (
    "source_format",
    "target_format",
    "error_code",
    "error_message",
)
TIMESTAMP_FIELDS = ("timestamp", "queued_at", "started_at", "finished_at")
VALID_STATES = frozenset({"INITIAL", "TRANSLATING", "COMPLETED", "TERMINAL"})
SAFE_PATH_PART = re.compile(r"[^A-Za-z0-9_.-]+")


def _timestamp(value: Any) -> datetime | None:
    if value is None or isinstance(value, bool) or not str(value).strip():
        return None
    try:
        parsed = datetime.fromisoformat(str(value).strip())
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _number(value: Any, field: str, errors: list[str]) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        errors.append(f"{field} must be numeric")
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        errors.append(f"{field} must be numeric")
        return None
    if not math.isfinite(number) or number < 0:
        errors.append(f"{field} must be a finite, non-negative number")
        return None
    return number


def validate_records(
    records: Iterable[dict[str, Any]], source_file: str = "input.jsonl"
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return canonical valid rows and auditable rejected rows.

    The original seven-field simulator shape remains supported.  Newer fields
    are optional so older dispatcher exports can still be ingested.
    """
    valid_rows: list[dict[str, Any]] = []
    rejected_rows: list[dict[str, Any]] = []
    seen_events: set[tuple[str, str]] = set()

    for source_row, original in enumerate(records, start=1):
        errors: list[str] = []
        if not isinstance(original, dict):
            rejected_rows.append(
                _rejection(
                    source_file, source_row, original, ["record must be a JSON object"]
                )
            )
            continue

        record = dict(original)
        # read_jsonl preserves physical line numbers even when malformed lines
        # occur between otherwise valid JSON objects.
        source_row = int(record.pop("_ingestion_source_row", source_row))
        original = dict(record)
        for field in REQUIRED_FIELDS:
            if (
                field not in record
                or record[field] is None
                or not str(record[field]).strip()
            ):
                errors.append(f"missing required field: {field}")

        for field in (*REQUIRED_FIELDS, *OPTIONAL_TEXT_FIELDS):
            value = record.get(field)
            if value is not None and not isinstance(value, (str, int, float)):
                errors.append(f"{field} must be a scalar value")
            elif value is not None:
                record[field] = str(value).strip()

        if record.get("state"):
            record["state"] = str(record["state"]).upper()
            if record["state"] not in VALID_STATES:
                errors.append(f"invalid state: {record['state']}")

        parsed_times = {
            field: _timestamp(record.get(field)) for field in TIMESTAMP_FIELDS
        }
        for field in TIMESTAMP_FIELDS:
            if record.get(field) is not None and parsed_times[field] is None:
                errors.append(f"{field} must be an ISO-8601 timestamp")
        if record.get("queued_at") is None:
            parsed_times["queued_at"] = parsed_times["timestamp"]

        event_time = parsed_times["timestamp"]
        queued_at = parsed_times["queued_at"]
        started_at = parsed_times["started_at"]
        finished_at = parsed_times["finished_at"]
        if event_time and queued_at and event_time < queued_at:
            errors.append("timestamp cannot be earlier than queued_at")
        if started_at and queued_at and started_at < queued_at:
            errors.append("started_at cannot be earlier than queued_at")
        if finished_at and started_at and finished_at < started_at:
            errors.append("finished_at cannot be earlier than started_at")
        if event_time and started_at and event_time < started_at:
            errors.append("timestamp cannot be earlier than started_at")
        if event_time and finished_at and event_time < finished_at:
            errors.append("timestamp cannot be earlier than finished_at")
        if finished_at and not started_at:
            errors.append("finished_at requires started_at")

        duration = _number(record.get("duration_seconds"), "duration_seconds", errors)
        queue_depth = _number(record.get("queue_depth"), "queue_depth", errors)
        file_size = _number(record.get("file_size_mb"), "file_size_mb", errors)
        if queue_depth is not None and not queue_depth.is_integer():
            errors.append("queue_depth must be an integer")
        if duration is None and started_at and finished_at:
            duration = (finished_at - started_at).total_seconds()

        if record.get("state") == "TERMINAL" and not record.get("error_code"):
            record["error_code"] = "UNSPECIFIED_ERROR"

        event_key = (
            str(record.get("job_id", "")),
            event_time.isoformat() if event_time else str(record.get("timestamp", "")),
        )
        if not errors and event_key in seen_events:
            errors.append("duplicate job_id and timestamp in source file")

        if errors:
            rejected_rows.append(_rejection(source_file, source_row, original, errors))
            continue

        seen_events.add(event_key)
        valid_rows.append(
            {
                "job_id": record["job_id"],
                "dispatcher_id": record["dispatcher_id"],
                "region": record["region"],
                "item": record["item"],
                "product_line": record["product_line"],
                "state": record["state"],
                "timestamp": event_time.isoformat(),
                "queued_at": queued_at.isoformat(),
                "started_at": started_at.isoformat() if started_at else None,
                "finished_at": finished_at.isoformat() if finished_at else None,
                "duration_seconds": duration,
                "queue_depth": int(queue_depth or 0),
                "file_size_mb": file_size,
                **{field: record.get(field) for field in OPTIONAL_TEXT_FIELDS},
                "source_file": source_file,
                "source_row": source_row,
            }
        )

    return valid_rows, rejected_rows


def _rejection(
    source_file: str, source_row: int, raw_record: Any, errors: list[str]
) -> dict[str, Any]:
    return {
        "source_file": source_file,
        "source_row": source_row,
        "error_messages": "; ".join(dict.fromkeys(errors)),
        "raw_record": raw_record,
    }


def read_jsonl(
    file_path: str | Path,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Read JSONL without allowing one malformed line to abort the whole file."""
    file_path = Path(file_path)
    records: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    with file_path.open("r", encoding="utf-8-sig") as source:
        for source_row, line in enumerate(source, start=1):
            if not line.strip():
                rejected.append(
                    _rejection(
                        file_path.name, source_row, line.rstrip("\r\n"), ["blank line"]
                    )
                )
                continue
            try:
                record = json.loads(line)
                if isinstance(record, dict):
                    record["_ingestion_source_row"] = source_row
                    records.append(record)
                else:
                    rejected.append(
                        _rejection(
                            file_path.name,
                            source_row,
                            record,
                            ["record must be a JSON object"],
                        )
                    )
            except json.JSONDecodeError as error:
                rejected.append(
                    _rejection(
                        file_path.name,
                        source_row,
                        line.rstrip("\r\n"),
                        [f"malformed JSON: {error.msg}"],
                    )
                )
    return records, rejected


def _write_jsonl(file_path: Path, records: Iterable[dict[str, Any]]) -> None:
    with file_path.open("w", encoding="utf-8", newline="\n") as output:
        for record in records:
            output.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")


def extract_and_validate(
    source_file: str | Path, work_dir: str | Path, run_id: str
) -> dict[str, Any]:
    source_path = Path(source_file)
    records, rejected = read_jsonl(source_path)
    valid, invalid = validate_records(records, source_path.name)
    rejected.extend(invalid)

    path_hash = hashlib.sha256(str(source_path).encode("utf-8")).hexdigest()[:8]
    batch_dir = (
        Path(work_dir)
        / SAFE_PATH_PART.sub("_", run_id)
        / f"{source_path.stem}-{path_hash}"
    )
    batch_dir.mkdir(parents=True, exist_ok=True)
    valid_path = batch_dir / "valid.jsonl"
    rejected_path = batch_dir / "rejected.jsonl"
    _write_jsonl(valid_path, valid)
    _write_jsonl(rejected_path, rejected)

    dispatcher_id = valid[0]["dispatcher_id"] if valid else source_path.stem
    checksum = hashlib.sha256(source_path.read_bytes()).hexdigest()
    return {
        "run_id": run_id,
        "source_file": source_path.name,
        "source_path": str(source_path),
        "dispatcher_id": dispatcher_id,
        "source_checksum": checksum,
        "records_read": len(valid) + len(rejected),
        "valid_records": len(valid),
        "rejected_records": len(rejected),
        "valid_path": str(valid_path),
        "rejected_path": str(rejected_path),
        "batch_dir": str(batch_dir),
    }


def discover_dispatcher_files(
    raw_dir: str | Path, logical_date: date | None = None
) -> list[str]:
    """Discover dated partitions first, with flat files supported for demos."""
    raw_dir = Path(raw_dir)
    if logical_date:
        dated_candidates = (
            raw_dir / logical_date.strftime("%Y%m%d"),
            raw_dir / logical_date.strftime("%Y/%m/%d"),
        )
        for partition in dated_candidates:
            if partition.is_dir():
                return sorted(str(path) for path in partition.glob("*.jsonl"))
    return sorted(str(path) for path in raw_dir.glob("*.jsonl"))
