"""Queue- and latency-aware dispatcher selection.

This component makes assignment decisions for *new* work.  It never rewrites the
observed dispatcher on historical job-event records used by the monitoring ETL.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType


@dataclass(frozen=True, slots=True)
class DispatcherLoad:
    dispatcher_id: str
    queue_depth: int
    recent_duration_seconds: float
    worker_capacity: int = 1
    terminal_rate: float = 0.0
    healthy: bool = True

    def __post_init__(self) -> None:
        if self.queue_depth < 0:
            raise ValueError("queue_depth cannot be negative")
        if self.recent_duration_seconds < 0:
            raise ValueError("recent_duration_seconds cannot be negative")
        if self.worker_capacity < 1:
            raise ValueError("worker_capacity must be at least 1")
        if not 0 <= self.terminal_rate <= 1:
            raise ValueError("terminal_rate must be between 0 and 1")


@dataclass(frozen=True, slots=True)
class DispatchDecision:
    dispatcher_id: str
    score: float
    candidate_scores: Mapping[str, float]


class LoadAwareDispatcher:
    """Select the healthy dispatcher with the lowest expected pressure.

    Score components are normalized so queue depth, processing latency, and
    recent terminal failures can be combined.  Capacity-aware queue scoring
    avoids overloading small workers, while a duration floor avoids a new server
    with no history receiving every request.  ``observe`` maintains an EWMA of
    recently completed jobs for deployments that only provide duration samples.
    """

    def __init__(
        self,
        *,
        target_duration_seconds: float = 300.0,
        queue_weight: float = 0.55,
        duration_weight: float = 0.35,
        failure_weight: float = 0.10,
        ewma_alpha: float = 0.25,
    ) -> None:
        if target_duration_seconds <= 0:
            raise ValueError("target_duration_seconds must be positive")
        weights = (queue_weight, duration_weight, failure_weight)
        if any(weight < 0 for weight in weights) or sum(weights) <= 0:
            raise ValueError("weights must be non-negative and not all zero")
        if not 0 < ewma_alpha <= 1:
            raise ValueError("ewma_alpha must be in (0, 1]")

        self.target_duration_seconds = target_duration_seconds
        self.queue_weight = queue_weight / sum(weights)
        self.duration_weight = duration_weight / sum(weights)
        self.failure_weight = failure_weight / sum(weights)
        self.ewma_alpha = ewma_alpha
        self._duration_history: dict[str, float] = {}

    def observe(self, dispatcher_id: str, duration_seconds: float) -> float:
        if duration_seconds < 0:
            raise ValueError("duration_seconds cannot be negative")
        previous = self._duration_history.get(dispatcher_id, duration_seconds)
        smoothed = self.ewma_alpha * duration_seconds + (1 - self.ewma_alpha) * previous
        self._duration_history[dispatcher_id] = smoothed
        return smoothed

    def score(self, load: DispatcherLoad) -> float:
        recent_duration = self._duration_history.get(
            load.dispatcher_id, load.recent_duration_seconds
        )
        # Include the incoming job in queue pressure and reserve one target
        # duration as a warm-start value for servers without much history.
        queue_pressure = (load.queue_depth + 1) / load.worker_capacity
        latency_pressure = (
            max(recent_duration, self.target_duration_seconds * 0.1)
            / self.target_duration_seconds
        )
        return round(
            self.queue_weight * queue_pressure
            + self.duration_weight * latency_pressure
            + self.failure_weight * load.terminal_rate,
            6,
        )

    def choose(self, candidates: Iterable[DispatcherLoad]) -> DispatchDecision:
        candidate_list = list(candidates)
        if not candidate_list:
            raise ValueError("At least one dispatcher candidate is required")
        identifiers = [candidate.dispatcher_id for candidate in candidate_list]
        if len(identifiers) != len(set(identifiers)):
            raise ValueError("Dispatcher candidate IDs must be unique")

        healthy = [candidate for candidate in candidate_list if candidate.healthy]
        if not healthy:
            raise RuntimeError("No healthy dispatcher is available")

        scores = {
            candidate.dispatcher_id: self.score(candidate) for candidate in healthy
        }
        # The ID tie-break makes routing deterministic and testable.
        selected_id = min(
            scores, key=lambda dispatcher_id: (scores[dispatcher_id], dispatcher_id)
        )
        return DispatchDecision(
            dispatcher_id=selected_id,
            score=scores[selected_id],
            candidate_scores=MappingProxyType(scores),
        )
