"""Failure/SLA notifications with an optional generic JSON webhook."""

from __future__ import annotations

import json
import logging
import os
from urllib.request import Request, urlopen

LOGGER = logging.getLogger(__name__)


def send_alert(event_type: str, message: str, **details: object) -> None:
    payload = {
        "event_type": event_type,
        "message": message,
        "details": {key: str(value) for key, value in details.items()},
    }
    LOGGER.error("PLM monitor alert: %s", json.dumps(payload, default=str))
    webhook_url = os.getenv("ALERT_WEBHOOK_URL")
    if not webhook_url:
        return
    try:
        request = Request(
            webhook_url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(request, timeout=5) as response:
            response.read()
    except Exception:  # Alert delivery must not mask the original task error.
        LOGGER.exception("Unable to deliver alert webhook")


def task_failure_alert(context: dict) -> None:
    instance = context.get("task_instance")
    send_alert(
        "TASK_FAILED",
        f"PLM dispatcher task failed: {getattr(instance, 'task_id', 'unknown')}",
        dag_id=getattr(instance, "dag_id", "unknown"),
        run_id=context.get("run_id"),
        logical_date=context.get("logical_date"),
        exception=context.get("exception"),
    )


def sla_miss_alert(dag, task_list, blocking_task_list, slas, blocking_tis) -> None:
    send_alert(
        "SLA_MISSED",
        "PLM dispatcher SLA missed",
        dag_id=getattr(dag, "dag_id", "unknown"),
        tasks=[str(task) for task in task_list],
        blocking_tasks=[str(task) for task in blocking_task_list],
    )
