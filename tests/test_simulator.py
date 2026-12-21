from __future__ import annotations

import json
import random
from datetime import date, datetime

from simulator.config import DISPATCHERS
from simulator.generator import generate_job
from simulator.main import generate_data


def test_generated_job_has_consistent_lifecycle():
    job = generate_job(
        "dispatcher-TEST-01",
        "test-region",
        {"COMPLETED": 1.0},
        1,
        date(2026, 1, 2),
        random.Random(42),
    )

    queued = datetime.fromisoformat(job["queued_at"])
    started = datetime.fromisoformat(job["started_at"])
    finished = datetime.fromisoformat(job["finished_at"])
    assert queued <= started <= finished
    assert job["timestamp"] == job["finished_at"]
    assert job["duration_seconds"] == round((finished - started).total_seconds(), 3)
    assert job["target_format"] == "JT"


def test_terminal_job_contains_failure_details():
    job = generate_job(
        "dispatcher-TEST-01",
        "test-region",
        {"TERMINAL": 1.0},
        1,
        date(2026, 1, 2),
        random.Random(42),
    )

    assert job["error_code"]
    assert "Synthetic failure" in job["error_message"]


def test_generator_is_reproducible_and_creates_every_dispatcher(tmp_path):
    first = generate_data(tmp_path / "first", 3, date(2026, 1, 2), seed=7)
    second = generate_data(tmp_path / "second", 3, date(2026, 1, 2), seed=7)

    assert len(first) == len(DISPATCHERS)
    for first_file, second_file in zip(first, second, strict=True):
        assert first_file.read_bytes() == second_file.read_bytes()
        lines = first_file.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 3
        assert all(json.loads(line)["job_id"] for line in lines)


def test_generator_protects_existing_files_by_default(tmp_path):
    generate_data(tmp_path, 1, date(2026, 1, 2))
    try:
        generate_data(tmp_path, 1, date(2026, 1, 2))
    except FileExistsError as error:
        assert "--overwrite" in str(error)
    else:
        raise AssertionError(
            "Existing generated data should not be silently overwritten"
        )
