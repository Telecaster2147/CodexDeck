"""Turn boundaries, lifecycle, recovery and protocol evidence."""

from __future__ import annotations

from dataclasses import dataclass, replace

from codexdeck.config import EVENT_LABELS, LIFECYCLE_LABELS
from codexdeck.models import (
    AttentionRequest,
    AttentionState,
    Confidence,
    LifecycleState,
    NetworkEvidence,
    NormalizedEvent,
    ProcessInfo,
    RecoveryState,
    SessionHealth,
    SessionIdentity,
)
from codexdeck.state_kinds import (
    ATTENTION_CLEAR_KINDS,
    CURRENT_TURN_KINDS,
    DISPLAY_PHASE_KINDS,
    LIFECYCLE_PHASE_KINDS,
    NON_SEMANTIC_KINDS,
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
        model_config = self._latest(authoritative, "MODEL_CONFIG")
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

    def _derive_lifecycle_axis(
        self,
        state: SessionHealth,
        authoritative: list[NormalizedEvent],
        context: TurnDerivationContext,
    ) -> None:
        task_terminal = context.task_terminal
        current_turn = context.current_turn
        relevant = context.relevant
        lifecycle_event = context.lifecycle_event
        process_exit = context.process_exit
        if process_exit and process_exit is authoritative[-1]:
            current_turn = False
            context.current_turn = False
            state.process_exited = True
            state.process_exited_at = process_exit.timestamp
        failure_event = context.failure_event
        compact_abort = context.compact_abort
        if not current_turn and task_terminal:
            terminal_states = {
                "TURN_FAILED": LifecycleState.FAILED,
                "TURN_ABORTED": LifecycleState.ABORTED,
            }
            state.lifecycle = terminal_states.get(task_terminal.kind, LifecycleState.COMPLETED)
            if task_terminal.kind == "TURN_FAILED":
                state.current_failure = task_terminal.failure
        elif failure_event:
            state.lifecycle = LifecycleState.FAILED
            state.current_failure = failure_event.failure
        elif compact_abort:
            state.lifecycle = LifecycleState.ABORTED
        elif current_turn and lifecycle_event:
            generating = {
                "MODEL_PROGRESS",
                "REASONING_SUMMARY",
                "PLAN_UPDATED",
                "RESPONSE_STARTED",
                "TOOL_COMPLETED",
                "FILE_CHANGE_APPLIED",
                "FILE_CHANGE_FAILED",
                "COMPACT_COMPLETED",
            }
            if context.compacting:
                state.lifecycle = LifecycleState.COMPACTING
            elif lifecycle_event.kind == "TOOL_RUNNING":
                state.lifecycle = LifecycleState.RUNNING_TOOL
            elif lifecycle_event.kind in generating:
                state.lifecycle = LifecycleState.GENERATING
            elif lifecycle_event.kind == "REQUEST_SENT":
                state.lifecycle = LifecycleState.WAITING_RESPONSE
            else:
                state.lifecycle = LifecycleState.STARTING
        if current_turn and not state.process_exited:
            start = self._latest(relevant, "TURN_STARTED")
            if start and start.metadata.get("continuation_trigger") in ("goal", "daemon_recovery"):
                state.continuation_trigger = start.metadata["continuation_trigger"]
            if (
                state.lifecycle == LifecycleState.RUNNING_TOOL
                and lifecycle_event is not None
                and lifecycle_event.source == "rollout"
                and lifecycle_event.metadata.get("tool_name") == "clock.sleep"
                and lifecycle_event.metadata.get("call_id")
                and (
                    not start or not lifecycle_event.turn_id
                    or lifecycle_event.turn_id == start.turn_id
                )
                and not lifecycle_event.clock_uncertain
            ):
                duration = lifecycle_event.metadata.get("sleep_duration_ms")
                if type(duration) is int and 1 <= duration <= 43_200_000:
                    state.resting_until = lifecycle_event.timestamp + duration / 1000
        if state.process_exited:
            state.lifecycle = LifecycleState.IDLE
            state.current_failure = None
        phase_event = (
            process_exit
            if state.process_exited and process_exit
            else task_terminal
            if task_terminal and not current_turn
            else context.compact_start
            if context.compacting
            else self._latest(relevant, *DISPLAY_PHASE_KINDS)
        )
        if phase_event:
            state.phase = EVENT_LABELS.get(
                phase_event.kind, LIFECYCLE_LABELS[state.lifecycle.value]
            )
            state.phase_since = phase_event.timestamp
            state.lifecycle_confidence = phase_event.confidence
            state.lifecycle_provenance = phase_event.provenance
        else:
            state.phase = LIFECYCLE_LABELS[state.lifecycle.value]

    def _derive_recovery_axis(
        self,
        state: SessionHealth,
        context: TurnDerivationContext,
    ) -> None:
        relevant = context.relevant
        task_terminal = context.task_terminal
        recovery_events = relevant
        if task_terminal and not context.current_turn:
            recovery_events = [
                event for event in relevant if event.timestamp > task_terminal.timestamp
            ]
        candidates = [
            event
            for event in (
                self._latest(recovery_events, "RECONNECTING"),
                self._latest(recovery_events, "TRANSPORT_FALLBACK"),
                self._latest(recovery_events, "RECOVERED"),
            )
            if event
        ]
        if candidates:
            state.recovery = RecoveryState(max(candidates, key=lambda event: event.timestamp).kind)
        if state.network.state.value == "SUSPECT" and state.recovery == RecoveryState.NONE:
            state.recovery = RecoveryState.SUSPECT

    @staticmethod
    def _derive_protocol_uncertainty(
        state: SessionHealth,
        relevant: list[NormalizedEvent],
    ) -> None:
        semantic = [
            event
            for event in relevant
            if (event.kind != "UNPARSED_PAYLOAD" and event.kind not in NON_SEMANTIC_KINDS)
            or (
                event.kind == "UNPARSED_PAYLOAD"
                and event.metadata.get("semantic_scope") != "auxiliary"
            )
        ]
        latest = semantic[-1] if semantic else None
        if latest is None or latest.kind != "UNPARSED_PAYLOAD":
            return
        scope = str(latest.metadata.get("semantic_scope") or "lifecycle")
        source_type = latest.unparsed.source_type if latest.unparsed is not None else "unknown"
        state.protocol_uncertain = True
        state.protocol_uncertainty_scope = scope
        state.protocol_uncertainty_reason = (
            f"最新协议记录 {source_type} 可能改变 {scope}；上一结论为 {state.phase}"
        )
        state.lifecycle_confidence = Confidence.LOW
        state.lifecycle_provenance = latest.provenance
        if scope == "attention":
            state.attention_confidence = Confidence.LOW
            state.attention_provenance = latest.provenance
            state.phase = "协议不确定（可能等待交互）"
        else:
            state.phase = "协议状态不确定"
