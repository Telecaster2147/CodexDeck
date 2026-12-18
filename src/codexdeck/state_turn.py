"""Turn boundaries, lifecycle, recovery and protocol evidence."""

from __future__ import annotations

from dataclasses import dataclass, replace

from codexdeck.models import (
    NetworkEvidence,
    NormalizedEvent,
    ProcessInfo,
    SessionHealth,
    SessionIdentity,
)
from codexdeck.state_summaries import SummaryDerivationMixin


@dataclass
class TurnDerivationContext:
    task_terminal: NormalizedEvent | None
    current_turn: bool
    relevant: list[NormalizedEvent]
    lifecycle_event: NormalizedEvent | None
    compact_start: NormalizedEvent | None
    compacting: bool
    failure_event: NormalizedEvent | None
    compact_abort: NormalizedEvent | None
    process_exit: NormalizedEvent | None


class TurnMixin(SummaryDerivationMixin):
    """Turn boundaries, lifecycle, recovery and protocol evidence."""

    events: dict[str | SessionIdentity, list[NormalizedEvent]]
    axis_baselines: dict[str | SessionIdentity, dict[str, NormalizedEvent]]
    lookback_seconds: int

    def _initial_derivation_state(
        self,
        key: str | SessionIdentity,
        process: ProcessInfo,
        network: NetworkEvidence,
        now: float,
    ) -> tuple[SessionHealth, list[NormalizedEvent], list[NormalizedEvent]]:
        all_events = self.events.get(key, [])
        decision_events = {
            event.source_id: event
            for event in (*all_events, *self.axis_baselines.get(key, {}).values())
        }
        authoritative = sorted(
            decision_events.values(), key=lambda event: (event.timestamp, event.source_id)
        )
        model_config = self._latest(all_events, "MODEL_CONFIG")
        if model_config:
            model = str(model_config.metadata.get("model") or "")
            reasoning_effort = str(model_config.metadata.get("reasoning_effort") or "")
            if model or reasoning_effort:
                process = replace(
                    process,
                    model=model or process.model,
                    reasoning_effort=reasoning_effort or process.reasoning_effort,
                )
        visible_cutoff = now - self.lookback_seconds
        state = SessionHealth(
            process.instance_id,
            process.session_id,
            process,
            network=network,
            events=[event for event in all_events if event.timestamp >= visible_cutoff],
            identity=key if isinstance(key, SessionIdentity) else None,
        )
        state.clock_assessments = self._clock_assessments(all_events)
        state.clock_uncertain = bool(state.clock_assessments)
        latest_failure = self._latest(authoritative, "TURN_FAILED", "COMPACT_FAILED")
        state.latest_failure = latest_failure.failure if latest_failure else None
        return state, all_events, authoritative
