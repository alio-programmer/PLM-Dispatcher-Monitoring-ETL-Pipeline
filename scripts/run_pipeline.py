"""Run the same ETL tasks without Airflow for local development or demos."""

from __future__ import annotations

import argparse
import os
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import uuid4

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from etl.extract import discover_dispatcher_files
from etl.load import finish_run, start_run
from etl.pipeline import DEFAULT_RAW_DIR, DEFAULT_WORK_DIR, process_dispatcher_file


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--raw-dir", type=Path, default=Path(os.getenv("RAW_DATA_DIR", DEFAULT_RAW_DIR))
    )
    parser.add_argument(
        "--work-dir",
        type=Path,
        default=Path(os.getenv("WORK_DATA_DIR", DEFAULT_WORK_DIR)),
    )
    parser.add_argument("--database-url", default=os.getenv("WAREHOUSE_DATABASE_URL"))
    parser.add_argument(
        "--logical-date", type=date.fromisoformat, default=datetime.now(UTC).date()
    )
    parser.add_argument("--run-id", default=f"local-{uuid4()}")
    parser.add_argument("--workers", type=int, default=4)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.workers < 1:
        raise ValueError("--workers must be at least 1")
    files = discover_dispatcher_files(args.raw_dir, args.logical_date)
    start_run(args.run_id, args.logical_date.isoformat(), len(files), args.database_url)
    print(f"Run {args.run_id}: discovered {len(files)} dispatcher files")

    failures: list[str] = []
    with ThreadPoolExecutor(max_workers=args.workers) as executor:
        futures = {
            executor.submit(
                process_dispatcher_file,
                source_file,
                run_id=args.run_id,
                work_dir=args.work_dir,
                dsn=args.database_url,
            ): source_file
            for source_file in files
        }
        for future in as_completed(futures):
            source_file = futures[future]
            try:
                result = future.result()
                print(
                    f"LOADED {result['dispatcher_id']}: "
                    f"{result['valid_records']} valid, {result['rejected_records']} rejected"
                )
            except Exception as error:  # noqa: BLE001 - isolate independent file failures
                failures.append(source_file)
                print(f"FAILED {source_file}: {error}", file=sys.stderr)

    summary = finish_run(args.run_id, len(files), args.database_url)
    print(f"Pipeline summary: {summary}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
