"""CLI for creating synthetic dispatcher JSONL exports."""

from __future__ import annotations

import argparse
import json
import random
from datetime import UTC, date, datetime
from pathlib import Path

from simulator.config import DISPATCHERS
from simulator.generator import generate_job

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def generate_data(
    output_dir: str | Path = PROJECT_ROOT / "data" / "raw",
    jobs_per_dispatcher: int = 1_000,
    event_date: date | None = None,
    seed: int = 42,
    overwrite: bool = False,
) -> list[Path]:
    if jobs_per_dispatcher < 1:
        raise ValueError("jobs_per_dispatcher must be at least 1")

    event_date = event_date or datetime.now(UTC).date()
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    generated_files: list[Path] = []

    for dispatcher in DISPATCHERS:
        dispatcher_id = dispatcher["dispatcher_id"]
        file_path = output_dir / f"{dispatcher_id}.jsonl"
        if file_path.exists() and not overwrite:
            raise FileExistsError(
                f"{file_path} already exists; choose another directory or use --overwrite"
            )

        # Independent streams make each dispatcher reproducible even if the
        # dispatcher list is reordered or generation is later parallelized.
        rng = random.Random(f"{seed}:{event_date}:{dispatcher_id}")
        with file_path.open("w", encoding="utf-8", newline="\n") as file:
            for job_number in range(1, jobs_per_dispatcher + 1):
                job = generate_job(
                    dispatcher_id=dispatcher_id,
                    region=dispatcher["region"],
                    state_weights=dispatcher["state_weights"],
                    job_number=job_number,
                    event_date=event_date,
                    rng=rng,
                )
                file.write(json.dumps(job, separators=(",", ":")) + "\n")

        generated_files.append(file_path)
        print(
            f"Generated {jobs_per_dispatcher:,} jobs for {dispatcher_id}: {file_path}"
        )

    return generated_files


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir", type=Path, default=PROJECT_ROOT / "data" / "raw"
    )
    parser.add_argument("--jobs", "--jobs-per-dispatcher", type=int, default=1_000)
    parser.add_argument(
        "--date", type=date.fromisoformat, default=datetime.now(UTC).date()
    )
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--overwrite", action="store_true")
    return parser.parse_args()


if __name__ == "__main__":
    arguments = parse_args()
    generate_data(
        output_dir=arguments.output_dir,
        jobs_per_dispatcher=arguments.jobs,
        event_date=arguments.date,
        seed=arguments.seed,
        overwrite=arguments.overwrite,
    )
