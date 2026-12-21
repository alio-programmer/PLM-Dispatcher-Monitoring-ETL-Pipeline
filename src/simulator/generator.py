"""Deterministic synthetic PLM conversion-job records.

The generated files contain synthetic data only; no company data is required to run
this project.  Timestamps represent a job's latest state-transition event.
"""

from __future__ import annotations

import random
import string
from collections.abc import Mapping
from datetime import UTC, date, datetime, time, timedelta

from simulator.config import PRODUCT_LINES

ERROR_CODES = ("CAD_READ_ERROR", "LICENSE_TIMEOUT", "WORKER_OOM", "WRITE_FAILED")
SOURCE_FORMATS = ("CATPart", "CATProduct", "JT", "STEP", "IGES")


def generate_job_id(
    dispatcher_id: str, job_number: int, event_date: date | None = None
) -> str:
    date_part = f"-{event_date:%Y%m%d}" if event_date else ""
    return f"{dispatcher_id.upper()}{date_part}-JOB-{job_number:07d}"


def generate_item_id(rng: random.Random | None = None) -> str:
    rng = rng or random
    digits = "".join(rng.choices(string.digits, k=6))
    suffix = rng.choice(string.ascii_uppercase)
    return f"A{digits}/0{suffix}"


def generate_product_line(rng: random.Random | None = None) -> str:
    return (rng or random).choice(PRODUCT_LINES)


def generate_state(
    state_weights: Mapping[str, float], rng: random.Random | None = None
) -> str:
    rng = rng or random
    return rng.choices(list(state_weights), weights=list(state_weights.values()), k=1)[
        0
    ]


def generate_timestamp(
    event_date: date | None = None, rng: random.Random | None = None
) -> str:
    """Return an ISO-8601 UTC timestamp within the requested day."""
    if event_date is None:
        return datetime.now(UTC).isoformat()
    rng = rng or random
    value = datetime.combine(event_date, time.min, tzinfo=UTC)
    return (value + timedelta(seconds=rng.randrange(86_400))).isoformat()


def generate_job(
    dispatcher_id: str,
    region: str,
    state_weights: Mapping[str, float],
    job_number: int,
    event_date: date | None = None,
    rng: random.Random | None = None,
) -> dict:
    """Generate one internally consistent conversion-job state record."""
    rng = rng or random
    state = generate_state(state_weights, rng)
    queued_at = datetime.fromisoformat(generate_timestamp(event_date, rng))
    queue_delay = timedelta(seconds=rng.randint(1, 900))
    started_at = queued_at + queue_delay

    # The weights deliberately make ASWS-08 failure-prone and ASSS-05
    # backlog-prone, which gives the monitoring dashboard something to reveal.
    duration_seconds = None
    started_value = None
    finished_at = None
    error_code = None
    error_message = None

    if state in {"TRANSLATING", "COMPLETED", "TERMINAL"}:
        started_value = started_at

    if state in {"COMPLETED", "TERMINAL"}:
        duration_seconds = round(rng.lognormvariate(5.0, 0.55), 3)
        if state == "TERMINAL":
            duration_seconds = round(duration_seconds * 1.35, 3)
            error_code = rng.choice(ERROR_CODES)
            error_message = f"Synthetic failure: {error_code}"
        finished_at = started_at + timedelta(seconds=duration_seconds)

    event_timestamp = finished_at or started_value or queued_at
    initial_weight = state_weights.get("INITIAL", 0.0)
    queue_depth = max(
        0,
        int(rng.gauss(8 + initial_weight * 240, 5 + initial_weight * 30)),
    )

    return {
        "job_id": generate_job_id(dispatcher_id, job_number, event_date),
        "dispatcher_id": dispatcher_id,
        "region": region,
        "item": generate_item_id(rng),
        "product_line": generate_product_line(rng),
        "state": state,
        "timestamp": event_timestamp.isoformat(),
        "queued_at": queued_at.isoformat(),
        "started_at": started_value.isoformat() if started_value else None,
        "finished_at": finished_at.isoformat() if finished_at else None,
        "duration_seconds": duration_seconds,
        "queue_depth": queue_depth,
        "file_size_mb": round(rng.uniform(0.5, 850.0), 2),
        "source_format": rng.choice(SOURCE_FORMATS),
        "target_format": "JT",
        "error_code": error_code,
        "error_message": error_message,
    }
