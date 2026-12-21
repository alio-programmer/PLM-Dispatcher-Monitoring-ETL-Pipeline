"""Flask web application replacing the three-page Power BI monitoring report."""

from __future__ import annotations

import csv
import io
import os
from datetime import datetime
from typing import Any

from flask import (
    Flask,
    Response,
    jsonify,
    render_template,
    request,
)

from dashboard.data_source import DataSourceManager


def _csv_safe(value: Any) -> Any:
    """Neutralize spreadsheet formula prefixes on exported text cells."""
    if isinstance(value, str) and value and value[0] in {"=", "+", "-", "@", "\t", "\r"}:
        return "'" + value
    return value


def _format_num(value: Any) -> str:
    if value is None:
        return "N/A"
    try:
        return f"{int(value):,}"
    except (TypeError, ValueError):
        return str(value)


def _format_dec(value: Any, digits: int = 2) -> str:
    if value is None:
        return "N/A"
    try:
        return f"{float(value):,.{digits}f}"
    except (TypeError, ValueError):
        return str(value)


def _format_pct(value: Any, digits: int = 2) -> str:
    if value is None:
        return "N/A"
    try:
        return f"{float(value):.{digits}f}%"
    except (TypeError, ValueError):
        return str(value)


def _short_date(iso_date: str | None) -> str:
    if not iso_date:
        return ""
    try:
        return datetime.fromisoformat(iso_date[:10]).strftime("%b %d")
    except ValueError:
        return str(iso_date)


def create_app(
    *,
    manager: DataSourceManager | None = None,
    testing: bool = False,
) -> Flask:
    app = Flask(
        __name__,
        template_folder="templates",
        static_folder="static",
    )
    app.config["TESTING"] = testing
    app.config["JSON_SORT_KEYS"] = False
    store = manager or DataSourceManager()
    app.extensions["dashboard_store"] = store

    app.jinja_env.filters["num"] = _format_num
    app.jinja_env.filters["dec"] = _format_dec
    app.jinja_env.filters["pct"] = _format_pct
    app.jinja_env.filters["shortdate"] = _short_date

    def _query_filters() -> tuple[str | None, str | None, str | None, str | None]:
        return (
            request.args.get("source"),
            request.args.get("start_date"),
            request.args.get("end_date"),
            request.args.get("region"),
        )

    @app.get("/")
    def overview_page() -> str:
        source, start_date, end_date, region = _query_filters()
        payload = store.build_overview(
            source=source, start_date=start_date, end_date=end_date, region=region
        )
        return render_template("overview.html", active_page="overview", data=payload)

    @app.get("/health")
    def health_page() -> str:
        source, start_date, end_date, region = _query_filters()
        payload = store.build_health(
            source=source, start_date=start_date, end_date=end_date, region=region
        )
        return render_template("health.html", active_page="health", data=payload)

    @app.get("/quality")
    def quality_page() -> str:
        source = request.args.get("source")
        start_date = request.args.get("start_date")
        end_date = request.args.get("end_date")
        query = request.args.get("q")
        payload = store.build_quality(
            source=source, start_date=start_date, end_date=end_date, query=query
        )
        return render_template("quality.html", active_page="quality", data=payload)

    @app.get("/api/overview")
    def api_overview():
        source, start_date, end_date, region = _query_filters()
        return jsonify(
            store.build_overview(
                source=source, start_date=start_date, end_date=end_date, region=region
            )
        )

    @app.get("/api/health")
    def api_health():
        source, start_date, end_date, region = _query_filters()
        return jsonify(
            store.build_health(
                source=source, start_date=start_date, end_date=end_date, region=region
            )
        )

    @app.get("/api/quality")
    def api_quality():
        source = request.args.get("source")
        start_date = request.args.get("start_date")
        end_date = request.args.get("end_date")
        query = request.args.get("q")
        return jsonify(
            store.build_quality(
                source=source, start_date=start_date, end_date=end_date, query=query
            )
        )

    @app.get("/api/status")
    def api_status():
        source = request.args.get("source")
        warehouse, active_key, notice = store.resolve_warehouse(source)
        return jsonify(
            {
                "active_source": active_key,
                "notice": notice,
                "meta": warehouse.get_metadata(),
                "sources": store.available_sources(),
            }
        )

    @app.post("/api/refresh")
    def api_refresh():
        source = request.args.get("source") or (
            (request.get_json(silent=True) or {}).get("source")
        )
        result = store.refresh_source(source)
        return jsonify(result)

    @app.get("/api/export/<page>.csv")
    def export_csv(page: str) -> Response:
        source, start_date, end_date, region = _query_filters()
        buf = io.StringIO()
        writer = csv.writer(buf)

        if page == "overview":
            payload = store.build_overview(
                source=source, start_date=start_date, end_date=end_date, region=region
            )
            writer.writerow(
                [
                    "region",
                    "health_status",
                    "dispatcher_count",
                    "total_jobs",
                    "completed_jobs",
                    "terminal_jobs",
                    "initial_jobs",
                    "translating_jobs",
                    "failure_rate_pct",
                    "initial_backlog_pct",
                    "throughput_per_hour",
                    "max_queue_depth",
                    "avg_duration_seconds",
                ]
            )
            for row in payload["regional_summary"]:
                writer.writerow(
                    [_csv_safe(row[c]) for c in (
                        "region",
                        "health_status",
                        "dispatcher_count",
                        "total_jobs",
                        "completed_jobs",
                        "terminal_jobs",
                        "initial_jobs",
                        "translating_jobs",
                        "failure_rate_pct",
                        "initial_backlog_pct",
                        "throughput_per_hour",
                        "max_queue_depth",
                        "avg_duration_seconds",
                    )]
                )
        elif page == "health":
            payload = store.build_health(
                source=source, start_date=start_date, end_date=end_date, region=region
            )
            writer.writerow(
                [
                    "metric_date",
                    "dispatcher_id",
                    "region",
                    "health_status",
                    "health_reason",
                    "total_jobs",
                    "terminal_jobs",
                    "failure_rate_pct",
                    "initial_backlog_pct",
                    "avg_queue_depth",
                    "max_queue_depth",
                    "avg_duration_seconds",
                    "p95_duration_seconds",
                ]
            )
            for row in payload["latest_health"]:
                writer.writerow(
                    [_csv_safe(row[c]) for c in (
                        "metric_date",
                        "dispatcher_id",
                        "region",
                        "health_status",
                        "health_reason",
                        "total_jobs",
                        "terminal_jobs",
                        "failure_rate_pct",
                        "initial_backlog_pct",
                        "avg_queue_depth",
                        "max_queue_depth",
                        "avg_duration_seconds",
                        "p95_duration_seconds",
                    )]
                )
        elif page == "quality":
            payload = store.build_quality(
                source=source,
                start_date=start_date,
                end_date=end_date,
                query=request.args.get("q"),
            )
            writer.writerow(
                [
                    "source_file",
                    "source_row",
                    "ingestion_run_id",
                    "error_messages",
                    "raw_record",
                    "rejected_at",
                ]
            )
            for row in payload["rejected_records"]:
                writer.writerow(
                    [_csv_safe(row[c]) for c in (
                        "source_file",
                        "source_row",
                        "ingestion_run_id",
                        "error_messages",
                        "raw_record",
                        "rejected_at",
                    )]
                )
        else:
            return Response("Unknown export target", status=404)

        return Response(
            buf.getvalue(),
            mimetype="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="plm_{page}.csv"',
            },
        )

    return app


def main() -> None:
    host = os.getenv("DASHBOARD_HOST", "127.0.0.1")
    port = int(os.getenv("DASHBOARD_PORT", "5000"))
    debug = os.getenv("DASHBOARD_DEBUG", "0") == "1"
    app = create_app()
    app.run(host=host, port=port, debug=debug)


if __name__ == "__main__":
    main()
