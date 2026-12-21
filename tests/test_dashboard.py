"""Tests for the Flask Power BI replacement dashboard and data layer."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from dashboard.app import create_app
from dashboard.data_source import DataSourceManager, classify_health
from dashboard.demo_seed import ensure_demo_dataset


def _build_test_manager(tmp_path: Path) -> DataSourceManager:
    demo_dir = tmp_path / "demo"
    raw_dir = tmp_path / "raw"
    cache_dir = tmp_path / "cache"
    raw_dir.mkdir(parents=True, exist_ok=True)
    ensure_demo_dataset(demo_dir, end_date=date(2026, 12, 22), overwrite=True)

    # Create a minimal 7-field legacy export in raw_dir to verify honest N/A handling.
    legacy_line = json.dumps(
        {
            "job_id": "DISPATCHER-USWS-01-LEGACY-1",
            "dispatcher_id": "dispatcher-USWS-01",
            "region": "us-east",
            "item": "A100001/0A",
            "product_line": "Electronics",
            "state": "COMPLETED",
            "timestamp": "2026-09-26T10:00:00+00:00",
        }
    )
    (raw_dir / "dispatcher-USWS-01.jsonl").write_text(
        legacy_line + "\n", encoding="utf-8"
    )

    return DataSourceManager(
        demo_dir=demo_dir,
        raw_dir=raw_dir,
        cache_dir=cache_dir,
        dsn="postgresql://invalid:invalid@127.0.0.1:1/none",
        auto_seed_demo=False,
    )


def test_classify_health_matches_schema_thresholds():
    assert classify_health(10.0, 0.0, 10)[0] == "CRITICAL"
    assert classify_health(12.0, 20.0, 120)[1] == (
        "High terminal rate; Initial-state backlog; Queue depth threshold exceeded"
    )
    assert classify_health(2.0, 15.0, 20)[0] == "WARNING"
    assert classify_health(2.0, 15.0, 20)[1] == "Initial-state backlog"
    assert classify_health(5.0, 2.0, 10)[0] == "WARNING"
    assert classify_health(1.0, 2.0, 50)[0] == "WARNING"
    assert classify_health(4.9, 14.9, 49)[0] == "HEALTHY"


def test_demo_seed_exact_seven_days_and_anomalies(tmp_path: Path):
    manager = _build_test_manager(tmp_path)
    overview = manager.build_overview(source="demo")
    assert overview["kpis"]["distinct_dates"] == 7
    assert overview["kpis"]["reconciled"] is True
    assert overview["kpis"]["reconciliation_diff"] == 0
    assert overview["meta"]["has_duration_data"] is True

    # Failure rate must equal terminal / total * 100 (never an average of percentages).
    expected_fail = round(
        overview["kpis"]["terminal_jobs"] * 100.0 / overview["kpis"]["total_jobs"], 2
    )
    assert overview["kpis"]["failure_rate_pct"] == expected_fail

    health = manager.build_health(source="demo")
    by_id = {row["dispatcher_id"]: row for row in health["latest_health"]}
    assert by_id["dispatcher-ASWS-08"]["health_status"] == "CRITICAL"
    assert "High terminal rate" in by_id["dispatcher-ASWS-08"]["health_reason"]
    assert by_id["dispatcher-ASSS-05"]["health_status"] in {"WARNING", "CRITICAL"}
    assert "Initial-state backlog" in by_id["dispatcher-ASSS-05"]["health_reason"]
    assert by_id["dispatcher-EUWS-03"]["health_status"] == "WARNING"
    assert all(row["avg_duration_seconds"] is not None for row in health["latest_health"])


def test_quality_quarantine_and_idempotent_refresh(tmp_path: Path):
    manager = _build_test_manager(tmp_path)
    quality_before = manager.build_quality(source="demo")
    assert quality_before["kpis"]["rejected_records"] > 0
    assert quality_before["kpis"]["rejected_excluded_ok"] is True
    assert quality_before["kpis"]["reconciled"] is True

    # Rebuilding cache must not double totals.
    manager.refresh_source("demo")
    quality_after = manager.build_quality(source="demo")
    assert quality_after["kpis"]["records_read"] == quality_before["kpis"]["records_read"]
    assert quality_after["kpis"]["valid_records"] == quality_before["kpis"]["valid_records"]
    assert (
        quality_after["kpis"]["rejected_records"]
        == quality_before["kpis"]["rejected_records"]
    )


def test_flask_pages_apis_and_csv_exports(tmp_path: Path):
    manager = _build_test_manager(tmp_path)
    app = create_app(manager=manager, testing=True)
    client = app.test_client()

    for route, needle in (
        ("/", b"Operations Overview"),
        ("/health", b"Dispatcher Health"),
        ("/quality", b"Pipeline Data Quality"),
    ):
        resp = client.get(route)
        assert resp.status_code == 200
        assert needle in resp.data

    # Legacy 7-field dataset reports N/A honestly instead of zero durations.
    raw_resp = client.get("/health?source=raw")
    assert raw_resp.status_code == 200
    assert b"N/A" in raw_resp.data
    assert b"7-field" in raw_resp.data

    # Region slicer filters overview payload.
    api_ov = client.get("/api/overview?source=demo&region=asia-west")
    assert api_ov.status_code == 200
    payload = api_ov.get_json()
    assert len(payload["regional_summary"]) == 1
    assert payload["regional_summary"][0]["region"] == "asia-west"
    assert payload["kpis"]["failure_rate_pct"] >= 20.0

    # Offline Postgres request falls back cleanly with a notice.
    pg_resp = client.get("/api/status?source=postgres")
    assert pg_resp.status_code == 200
    pg_json = pg_resp.get_json()
    assert pg_json["active_source"] == "demo"
    assert pg_json["notice"]

    # CSV exports succeed.
    for target in ("overview", "health", "quality"):
        csv_resp = client.get(f"/api/export/{target}.csv?source=demo")
        assert csv_resp.status_code == 200
        assert csv_resp.mimetype == "text/csv"
        assert len(csv_resp.data.splitlines()) >= 2

    assert client.get("/api/export/unknown.csv").status_code == 404
