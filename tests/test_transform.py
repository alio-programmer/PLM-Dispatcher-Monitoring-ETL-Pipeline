from __future__ import annotations

import json

import pandas as pd

from etl.extract import validate_records
from etl.transform import transform_batch, transform_frame


def test_transform_adds_monitoring_dimensions(sample_record):
    valid, _ = validate_records([sample_record])
    frame = transform_frame(pd.DataFrame(valid), "run-42")

    row = frame.iloc[0]
    assert row["event_date"] == "2026-01-02"
    assert row["status_category"] == "SUCCEEDED"
    assert bool(row["is_completed"])
    assert not bool(row["is_failed"])
    assert row["processing_minutes"] == 50
    assert row["ingestion_run_id"] == "run-42"


def test_transform_calculates_missing_duration(sample_record):
    sample_record["duration_seconds"] = None
    valid, _ = validate_records([sample_record])

    # Validation derives the duration before Pandas performs its own safe fill.
    assert valid[0]["duration_seconds"] == 3000
    frame = transform_frame(pd.DataFrame(valid), "run-42")
    assert frame.iloc[0]["duration_seconds"] == 3000


def test_transform_batch_round_trips_json(tmp_path, sample_record):
    valid_path = tmp_path / "valid.jsonl"
    valid, _ = validate_records([sample_record])
    valid_path.write_text(json.dumps(valid[0]) + "\n", encoding="utf-8")

    result = transform_batch(
        {
            "run_id": "run-json",
            "valid_path": str(valid_path),
            "batch_dir": str(tmp_path),
        }
    )

    with open(result["transformed_path"], encoding="utf-8") as transformed_file:
        transformed = json.loads(transformed_file.readline())
    assert result["event_dates"] == ["2026-01-02"]
    assert transformed["status_category"] == "SUCCEEDED"
    assert transformed["ingestion_run_id"] == "run-json"
    assert transformed["timestamp"].endswith("+00:00")


def test_empty_batch_is_not_an_error(tmp_path):
    valid_path = tmp_path / "valid.jsonl"
    valid_path.write_text("", encoding="utf-8")
    result = transform_batch(
        {"run_id": "empty", "valid_path": str(valid_path), "batch_dir": str(tmp_path)}
    )

    assert result["event_dates"] == []
    assert (tmp_path / "transformed.jsonl").read_text(encoding="utf-8") == ""
