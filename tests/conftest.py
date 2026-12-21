from __future__ import annotations

import pytest


@pytest.fixture
def sample_record() -> dict:
    return {
        "job_id": "DISPATCHER-TEST-JOB-0000001",
        "dispatcher_id": "dispatcher-TEST-01",
        "region": "test-region",
        "item": "A123456/0Z",
        "product_line": "Electronics",
        "state": "COMPLETED",
        "timestamp": "2026-01-02T01:00:00+00:00",
        "queued_at": "2026-01-02T00:00:00+00:00",
        "started_at": "2026-01-02T00:10:00+00:00",
        "finished_at": "2026-01-02T01:00:00+00:00",
        "duration_seconds": 3000.0,
        "queue_depth": 4,
        "file_size_mb": 25.5,
        "source_format": "CATPart",
        "target_format": "JT",
        "error_code": None,
        "error_message": None,
    }
