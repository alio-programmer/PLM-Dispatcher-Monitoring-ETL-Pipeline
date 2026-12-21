"""Deterministic multi-day synthetic exports for the local dashboard demo.

Writes dated partitions under ``data/demo/YYYYMMDD/`` (never touching ``data/raw``)
and includes a small, deterministic set of invalid JSONL rows so the Pipeline Data
Quality page demonstrates the real quarantine logic in ``src/etl/extract.py``.
"""

from __future__ import annotations

import json
import random
from datetime import date, datetime, timedelta
from pathlib import Path

from simulator.config import DISPATCHERS
from simulator.generator import generate_job

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DEMO_DIR = PROJECT_ROOT / "data" / "demo"

# Varying daily per-dispatcher job volume gives realistic trend movement while
# keeping the simulator's exact state weights and anomaly profiles intact.
DEFAULT_DAILY_VOLUMES = (
    (6, 310),
    (5, 340),
    (4, 365),
    (3, 390),
    (2, 295),
    (1, 355),
    (0, 380),
)


def _malformed_samples(
    dispatcher_id: str,
    region: str,
    event_date: date,
    valid_sample: dict,
    day_offset: int,
) -> list[str]:
    """Return realistic bad JSONL lines exercising distinct validator checks."""
    date_iso = f"{event_date.isoformat()}T12:00:00+00:00"
    later_iso = f"{event_date.isoformat()}T12:15:00+00:00"
    samples: list[str] = []

    if dispatcher_id == "dispatcher-ASWS-08":
        samples.append(
            f'{{"job_id": "{dispatcher_id.upper()}-{event_date:%Y%m%d}-BAD-JSON", "state": "TERMINAL"'
        )
        samples.append(
            json.dumps(
                {
                    "job_id": f"{dispatcher_id.upper()}-{event_date:%Y%m%d}-BAD-TIME",
                    "dispatcher_id": dispatcher_id,
                    "region": region,
                    "item": "A990001/0X",
                    "product_line": "Electronics",
                    "state": "COMPLETED",
                    "timestamp": later_iso,
                    "queued_at": date_iso,
                    "started_at": later_iso,
                    "finished_at": date_iso,
                    "duration_seconds": 120.0,
                    "queue_depth": 18,
                },
                separators=(",", ":"),
            )
        )

    if dispatcher_id == "dispatcher-ASSS-05":
        samples.append(
            json.dumps(
                {
                    "job_id": f"{dispatcher_id.upper()}-{event_date:%Y%m%d}-MISSING-ITEM",
                    "dispatcher_id": dispatcher_id,
                    "region": region,
                    "item": "",
                    "product_line": "Air Care",
                    "state": "INITIAL",
                    "timestamp": date_iso,
                    "queue_depth": 62,
                },
                separators=(",", ":"),
            )
        )
        if day_offset % 2 == 0:
            samples.append(
                json.dumps(
                    {
                        "job_id": f"{dispatcher_id.upper()}-{event_date:%Y%m%d}-BAD-QUEUE",
                        "dispatcher_id": dispatcher_id,
                        "region": region,
                        "item": "A441209/0K",
                        "product_line": "Small Appliances",
                        "state": "INITIAL",
                        "timestamp": date_iso,
                        "queue_depth": 41.5,
                    },
                    separators=(",", ":"),
                )
            )

    if dispatcher_id == "dispatcher-EUWS-03" and day_offset in {1, 3, 5}:
        samples.append(
            json.dumps(
                {
                    "job_id": f"{dispatcher_id.upper()}-{event_date:%Y%m%d}-BAD-STATE",
                    "dispatcher_id": dispatcher_id,
                    "region": region,
                    "item": "A311004/0M",
                    "product_line": "Food Preparation",
                    "state": "PENDING_RETRY",
                    "timestamp": date_iso,
                    "queue_depth": 12,
                },
                separators=(",", ":"),
            )
        )

    if dispatcher_id == "dispatcher-USWS-01" and day_offset in {0, 2, 4, 6}:
        # Duplicate natural key (job_id, timestamp) against an emitted valid row.
        samples.append(json.dumps(valid_sample, separators=(",", ":")))

    if dispatcher_id == "dispatcher-BRWS-09" and day_offset in {0, 3}:
        samples.append(
            json.dumps(
                {
                    "job_id": f"{dispatcher_id.upper()}-{event_date:%Y%m%d}-NEG-DUR",
                    "dispatcher_id": dispatcher_id,
                    "region": region,
                    "item": "A771122/0Q",
                    "product_line": "Modularization",
                    "state": "COMPLETED",
                    "timestamp": date_iso,
                    "duration_seconds": -42.5,
                    "queue_depth": 7,
                },
                separators=(",", ":"),
            )
        )

    return samples


def ensure_demo_dataset(
    demo_dir: str | Path = DEFAULT_DEMO_DIR,
    *,
    end_date: date = date(2026, 12, 22),
    seed: int = 42,
    overwrite: bool = False,
) -> dict[str, int | str]:
    """Ensure a deterministic 7-day synthetic demo dataset exists in ``demo_dir``."""
    demo_path = Path(demo_dir)
    existing = list(demo_path.glob("*/*.jsonl")) + list(demo_path.glob("*.jsonl"))
    if existing and not overwrite:
        return {
            "demo_dir": str(demo_path),
            "files": len(existing),
            "generated": 0,
        }

    demo_path.mkdir(parents=True, exist_ok=True)
    files_written = 0
    valid_written = 0
    injected_invalid = 0

    for days_ago, jobs_per_dispatcher in DEFAULT_DAILY_VOLUMES:
        event_date = end_date - timedelta(days=days_ago)
        partition_dir = demo_path / event_date.strftime("%Y%m%d")
        partition_dir.mkdir(parents=True, exist_ok=True)

        for dispatcher in DISPATCHERS:
            dispatcher_id = dispatcher["dispatcher_id"]
            region = dispatcher["region"]
            file_path = partition_dir / f"{dispatcher_id}.jsonl"
            rng = random.Random(f"{seed}:{event_date}:{dispatcher_id}")

            with file_path.open("w", encoding="utf-8", newline="\n") as handle:
                sample_job: dict = {}
                for job_number in range(1, jobs_per_dispatcher + 1):
                    job = generate_job(
                        dispatcher_id=dispatcher_id,
                        region=region,
                        state_weights=dispatcher["state_weights"],
                        job_number=job_number,
                        event_date=event_date,
                        rng=rng,
                    )
                    # Shift late-night spillover jobs slightly earlier so each
                    # daily partition owns 100% of its events on event_date.
                    ts = datetime.fromisoformat(job["timestamp"])
                    if ts.date() > event_date:
                        overflow = (ts - datetime(event_date.year, event_date.month, event_date.day, 23, 55, 0, tzinfo=ts.tzinfo))
                        for key in ("timestamp", "queued_at", "started_at", "finished_at"):
                            if job.get(key):
                                job[key] = (datetime.fromisoformat(job[key]) - overflow).isoformat()
                    if job_number == 1:
                        sample_job = job
                    handle.write(json.dumps(job, separators=(",", ":")) + "\n")
                    valid_written += 1

                for bad_line in _malformed_samples(
                    dispatcher_id, region, event_date, sample_job, days_ago
                ):
                    handle.write(bad_line + "\n")
                    injected_invalid += 1

            files_written += 1

    return {
        "demo_dir": str(demo_path),
        "files": files_written,
        "generated": 1,
        "valid_target": valid_written,
        "injected_invalid": injected_invalid,
    }


if __name__ == "__main__":
    summary = ensure_demo_dataset(overwrite=True)
    print(f"Seeded demo dataset: {summary}")
