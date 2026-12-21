"""Launch the local Flask dashboard replacing the Power BI Desktop report.

Usage:
    python scripts/run_dashboard.py
    python scripts/run_dashboard.py --port 5050 --reseed-demo
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from dashboard.app import create_app
from dashboard.data_source import DataSourceManager
from dashboard.demo_seed import ensure_demo_dataset


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=os.getenv("DASHBOARD_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("DASHBOARD_PORT", "5000")))
    parser.add_argument("--debug", action="store_true")
    parser.add_argument(
        "--reseed-demo",
        action="store_true",
        help="Regenerate the deterministic 7-day data/demo dataset before launch.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.reseed_demo:
        result = ensure_demo_dataset(overwrite=True)
        print(f"Reseeded demo dataset: {result}")

    manager = DataSourceManager()
    warehouse, active_key, notice = manager.resolve_warehouse()
    meta = warehouse.get_metadata()
    print(
        f"PLM Dispatcher Dashboard starting at http://{args.host}:{args.port} "
        f"[source={active_key} ({meta['backend_label']}), "
        f"valid={meta['valid_count']:,}, rejected={meta['rejected_count']:,}]"
    )
    if notice:
        print(f"Notice: {notice}")

    app = create_app(manager=manager)
    app.run(host=args.host, port=args.port, debug=args.debug)


if __name__ == "__main__":
    main()
