from __future__ import annotations

import json

import pytest

from etl.extract import extract_and_validate, read_jsonl, validate_records


def test_valid_record_is_canonicalized(sample_record):
    valid, rejected = validate_records([sample_record])

    assert rejected == []
    assert len(valid) == 1
    assert valid[0]["state"] == "COMPLETED"
    assert valid[0]["queue_depth"] == 4
    assert valid[0]["source_row"] == 1


def test_legacy_seven_field_record_is_supported(sample_record):
    legacy = {
        key: sample_record[key]
        for key in (
            "job_id",
            "dispatcher_id",
            "region",
            "item",
            "product_line",
            "state",
            "timestamp",
        )
    }
    valid, rejected = validate_records([legacy])

    assert rejected == []
    assert valid[0]["queued_at"] == legacy["timestamp"]
    assert valid[0]["queue_depth"] == 0
    assert valid[0]["duration_seconds"] is None


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("job_id", None, "missing required field: job_id"),
        ("state", "unknown", "invalid state: UNKNOWN"),
        ("timestamp", "not-a-date", "timestamp must be an ISO-8601 timestamp"),
        ("queue_depth", -1, "queue_depth must be a finite, non-negative number"),
        ("queue_depth", 1.5, "queue_depth must be an integer"),
    ],
)
def test_bad_rows_are_quarantined_with_reason(sample_record, field, value, message):
    sample_record[field] = value
    valid, rejected = validate_records([sample_record])

    assert valid == []
    assert len(rejected) == 1
    assert message in rejected[0]["error_messages"]
    assert rejected[0]["raw_record"][field] == value


def test_chronology_and_duplicate_checks(sample_record):
    # Equivalent ISO-8601 spellings must resolve to the same UTC natural key.
    duplicate = dict(sample_record, timestamp="2026-01-02T01:00:00Z")
    invalid_time = dict(sample_record, job_id="JOB-2")
    invalid_time["started_at"] = "2026-01-01T23:00:00+00:00"

    valid, rejected = validate_records([sample_record, duplicate, invalid_time])

    assert len(valid) == 1
    assert len(rejected) == 2
    assert "duplicate job_id" in rejected[0]["error_messages"]
    assert "started_at cannot be earlier" in rejected[1]["error_messages"]


def test_terminal_rows_receive_explicit_fallback_error(sample_record):
    sample_record.update(state="TERMINAL", error_code=None, error_message=None)
    valid, rejected = validate_records([sample_record])

    assert not rejected
    assert valid[0]["error_code"] == "UNSPECIFIED_ERROR"


def test_extract_preserves_physical_line_numbers_and_counts(tmp_path, sample_record):
    source = tmp_path / "dispatcher-TEST-01.jsonl"
    source.write_text(
        json.dumps(sample_record)
        + "\n{malformed-json}\n"
        + json.dumps(dict(sample_record, job_id="JOB-2"))
        + "\n",
        encoding="utf-8",
    )

    manifest = extract_and_validate(source, tmp_path / "work", "run-1")

    assert manifest["records_read"] == 3
    assert manifest["valid_records"] == 2
    assert manifest["rejected_records"] == 1
    with open(manifest["rejected_path"], encoding="utf-8") as rejected_file:
        rejected = json.loads(rejected_file.readline())
    assert rejected["source_row"] == 2
    assert "malformed JSON" in rejected["error_messages"]


def test_read_jsonl_rejects_blank_lines(tmp_path):
    source = tmp_path / "empty-line.jsonl"
    source.write_text("\n", encoding="utf-8")

    records, rejected = read_jsonl(source)

    assert records == []
    assert rejected[0]["error_messages"] == "blank line"
