from __future__ import annotations

from unittest.mock import Mock

from etl.load import _refresh_metrics


def test_refresh_uses_separate_statements_and_binds_run_id_once():
    connection = Mock()

    _refresh_metrics(connection, "run-123")

    # CREATE affected dates, DELETE/INSERT dispatcher metrics, DELETE/INSERT
    # region metrics. They must not be sent as one parameterized prepared query.
    assert connection.execute.call_count == 5
    first_call = connection.execute.call_args_list[0]
    assert first_call.args[1] == {"run_id": "run-123"}
    assert "CREATE TEMP TABLE affected_metric_dates" in first_call.args[0]
    for call in connection.execute.call_args_list[1:]:
        assert call.args[1] is None
