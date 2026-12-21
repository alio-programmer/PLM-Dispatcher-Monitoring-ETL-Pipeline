"""Pandas transformations for monitoring-ready conversion events."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd

STATE_CATEGORIES = {
    "INITIAL": "PENDING",
    "TRANSLATING": "PROCESSING",
    "COMPLETED": "SUCCEEDED",
    "TERMINAL": "FAILED",
}
TIMESTAMP_COLUMNS = ("timestamp", "queued_at", "started_at", "finished_at")


def transform_frame(frame: pd.DataFrame, run_id: str) -> pd.DataFrame:
    if frame.empty:
        return frame.copy()

    transformed = frame.copy()
    for column in TIMESTAMP_COLUMNS:
        transformed[column] = pd.to_datetime(
            transformed[column], format="ISO8601", utc=True, errors="raise"
        )

    started = transformed["started_at"]
    finished = transformed["finished_at"]
    calculated_duration = (finished - started).dt.total_seconds()
    transformed["duration_seconds"] = pd.to_numeric(
        transformed["duration_seconds"], errors="coerce"
    ).fillna(calculated_duration)
    transformed["queue_depth"] = pd.to_numeric(
        transformed["queue_depth"], errors="raise"
    ).astype("int64")
    transformed["file_size_mb"] = pd.to_numeric(
        transformed["file_size_mb"], errors="coerce"
    )

    transformed["event_date"] = transformed["timestamp"].dt.date.astype(str)
    transformed["status_category"] = transformed["state"].map(STATE_CATEGORIES)
    if transformed["status_category"].isna().any():
        raise ValueError("Validation allowed an unsupported state into transform")
    transformed["is_failed"] = transformed["state"].eq("TERMINAL")
    transformed["is_completed"] = transformed["state"].eq("COMPLETED")
    transformed["is_pending"] = transformed["state"].isin(["INITIAL", "TRANSLATING"])
    transformed["processing_minutes"] = (transformed["duration_seconds"] / 60).round(3)
    transformed["ingestion_run_id"] = run_id
    return transformed


def _read_jsonl(file_path: str | Path) -> list[dict[str, Any]]:
    with Path(file_path).open("r", encoding="utf-8") as source:
        return [json.loads(line) for line in source if line.strip()]


def transform_batch(manifest: dict[str, Any]) -> dict[str, Any]:
    records = _read_jsonl(manifest["valid_path"])
    frame = transform_frame(pd.DataFrame.from_records(records), manifest["run_id"])
    transformed_path = Path(manifest["batch_dir"]) / "transformed.jsonl"

    if frame.empty:
        transformed_path.write_text("", encoding="utf-8")
    else:
        # ISO timestamps and plain JSON nulls keep the Airflow XCom boundary
        # portable and avoid requiring a Parquet engine in the scheduler image.
        output = frame.copy()
        for column in TIMESTAMP_COLUMNS:
            output[column] = output[column].map(
                lambda value: value.isoformat() if pd.notna(value) else None
            )
        output.to_json(
            transformed_path,
            orient="records",
            lines=True,
            force_ascii=False,
            date_format="iso",
        )

    result = dict(manifest)
    result["transformed_path"] = str(transformed_path)
    result["event_dates"] = (
        sorted(frame["event_date"].unique().tolist()) if not frame.empty else []
    )
    return result
