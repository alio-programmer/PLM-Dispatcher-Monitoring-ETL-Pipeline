"""Shared orchestration-independent ETL entry points."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from etl.extract import extract_and_validate
from etl.load import load_batch
from etl.transform import transform_batch

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_RAW_DIR = PROJECT_ROOT / "data" / "raw"
DEFAULT_WORK_DIR = PROJECT_ROOT / "data" / "work"


def process_dispatcher_file(
    source_file: str,
    *,
    run_id: str,
    work_dir: str | Path = DEFAULT_WORK_DIR,
    dsn: str | None = None,
) -> dict[str, Any]:
    manifest = extract_and_validate(source_file, work_dir, run_id)
    manifest = transform_batch(manifest)
    return load_batch(manifest, dsn)
