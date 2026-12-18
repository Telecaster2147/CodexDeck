"""Turn boundaries, lifecycle, recovery and protocol evidence."""

from __future__ import annotations

from dataclasses import dataclass, replace

from codexdeck.models import (
    AttentionRequest,
    AttentionState,
    NetworkEvidence,
    NormalizedEvent,
    ProcessInfo,
    SessionHealth,
    SessionIdentity,
)
from codexdeck.state_kinds import (
    ATTENTION_CLEAR_KINDS,
    CURRENT_TURN_KINDS,
    LIFECYCLE_PHASE_KINDS,
    TERMINAL_KINDS,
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

    def _turn_derivation_context(
        self,
        authoritative: list[NormalizedEvent],
    ) -> TurnDerivationContext:
        process_resume = self._latest(authoritative, "PROCESS_RESUMED")
        state_events = [
            event
            for event in authoritative
            if not process_resume or event.timestamp >= process_resume.timestamp
        ]
        task_start = self._latest(state_events, "TURN_STARTED")
        task_terminal = self._latest(state_events, *TERMINAL_KINDS)
        current_turn = bool(
            task_start and (not task_terminal or task_start.timestamp > task_terminal.timestamp)
        )
        relevant = [
            event
            for event in state_events
            if not task_start or event.timestamp >= task_start.timestamp
        ]
        if not current_turn:
            # A new turn can be visible before its start record reaches the observer.
            after_terminal = [
                event
                for event in relevant
                if not task_terminal
                or (
                    event.timestamp > task_terminal.timestamp
                    and (not event.turn_id or event.turn_id != task_terminal.turn_id)
                )
            ]
            if any(event.kind in CURRENT_TURN_KINDS for event in after_terminal):
                current_turn = True
                relevant = after_terminal
        compact_start = self._latest(relevant, "COMPACTING")
        compact_end = self._latest(
            relevant,
            "COMPACT_COMPLETED",
            "COMPACT_FAILED",
            "COMPACT_ABORTED",
            *TERMINAL_KINDS,
        )
        return TurnDerivationContext(
            task_terminal=task_terminal,
            current_turn=current_turn,
            relevant=relevant,
            lifecycle_event=self._latest(relevant, *LIFECYCLE_PHASE_KINDS),
            compact_start=compact_start,
            compacting=bool(
                compact_start
                and (compact_end is None or compact_start.timestamp > compact_end.timestamp)
            ),
            failure_event=self._latest(relevant, "TURN_FAILED", "COMPACT_FAILED"),
            compact_abort=self._latest(relevant, "COMPACT_ABORTED"),
            process_exit=self._latest(authoritative, "PROCESS_EXITED", "SESSION_CLOSED"),
        )

    def _derive_attention_axis(
        self,
        state: SessionHealth,
        relevant: list[NormalizedEvent],
    ) -> None:
        attention_event = self._latest(relevant, "ACTION_REQUIRED")
        attention_clear = self._latest(relevant, *ATTENTION_CLEAR_KINDS)
        if not attention_event or (
            attention_clear is not None and attention_event.timestamp <= attention_clear.timestamp
        ):
            return
        attention_name = str(attention_event.metadata.get("attention_state") or "USER_INPUT")
        try:
            state.attention = AttentionState(attention_name)
        except ValueError:
            state.attention = AttentionState.USER_INPUT
        state.attention_request = AttentionRequest(
            state=state.attention,
            request_id=str(attention_event.metadata.get("request_id") or ""),
            call_id=str(attention_event.metadata.get("call_id") or ""),
            turn_id=attention_event.turn_id,
            summary=attention_event.summary,
            detail=attention_event.detail,
            started_at=attention_event.timestamp,
            observed_at=attention_event.observed_at,
            provenance=attention_event.provenance,
        )
        state.attention_confidence = attention_event.confidence
        state.attention_provenance = attention_event.provenance
