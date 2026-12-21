from __future__ import annotations

import pytest

from dispatch.load_balancer import DispatcherLoad, LoadAwareDispatcher


def load(dispatcher_id: str, **changes) -> DispatcherLoad:
    values = {
        "dispatcher_id": dispatcher_id,
        "queue_depth": 2,
        "recent_duration_seconds": 120,
        "worker_capacity": 2,
        "terminal_rate": 0.02,
    }
    values.update(changes)
    return DispatcherLoad(**values)


def test_prefers_lower_queue_instead_of_round_robin():
    router = LoadAwareDispatcher()
    decision = router.choose(
        [load("busy", queue_depth=30), load("available", queue_depth=1)]
    )

    assert decision.dispatcher_id == "available"
    assert decision.score < decision.candidate_scores["busy"]


def test_normalizes_queue_by_worker_capacity():
    router = LoadAwareDispatcher()
    decision = router.choose(
        [
            load("large-pool", queue_depth=6, worker_capacity=4),
            load("single-worker", queue_depth=2, worker_capacity=1),
        ]
    )

    assert decision.dispatcher_id == "large-pool"


def test_recent_duration_changes_assignment():
    router = LoadAwareDispatcher(target_duration_seconds=300)
    decision = router.choose(
        [
            load("slow", queue_depth=0, recent_duration_seconds=900),
            load("fast", queue_depth=1, recent_duration_seconds=60),
        ]
    )

    assert decision.dispatcher_id == "fast"


def test_unhealthy_dispatchers_are_excluded():
    router = LoadAwareDispatcher()
    decision = router.choose(
        [load("offline", queue_depth=0, healthy=False), load("online", queue_depth=20)]
    )

    assert list(decision.candidate_scores) == ["online"]
    assert decision.dispatcher_id == "online"


def test_no_healthy_dispatcher_is_an_explicit_error():
    router = LoadAwareDispatcher()
    with pytest.raises(RuntimeError, match="No healthy dispatcher"):
        router.choose([load("offline", healthy=False)])


def test_observe_maintains_ewma_duration_history():
    router = LoadAwareDispatcher(ewma_alpha=0.25)

    assert router.observe("worker", 100) == 100
    assert router.observe("worker", 300) == 150
    assert router.score(load("worker", recent_duration_seconds=999)) == pytest.approx(
        router.score(load("worker", recent_duration_seconds=150))
    )


def test_deterministic_tie_break():
    router = LoadAwareDispatcher()
    decision = router.choose([load("worker-b"), load("worker-a")])
    assert decision.dispatcher_id == "worker-a"
