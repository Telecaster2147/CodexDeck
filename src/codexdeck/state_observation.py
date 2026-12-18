"""Observation freshness, silence classification and timeout alerts."""

from __future__ import annotations

from dataclasses import replace

from codexdeck.config import EVENT_LABELS
from codexdeck.models import NormalizedEvent, ObservationPulse, SessionHealth
from codexdeck.state_kinds import NON_SEMANTIC_KINDS
from codexdeck.state_summaries import SummaryDerivationMixin


class ObservationMixin(SummaryDerivationMixin):
    """Observation freshness, silence classification and timeout alerts."""

    @classmethod
    def _finalize_observation(
        cls,
        state: SessionHealth,
        events: list[NormalizedEvent],
        pulse: ObservationPulse,
        now: float,
    ) -> ObservationPulse:
        semantic = next(
            (event for event in reversed(events) if event.kind not in NON_SEMANTIC_KINDS),
            None,
        )
        turn_start = cls._latest(events, "TURN_STARTED")
        token_event = cls._latest(events, "TOKEN_USAGE")
        auto_limit = cls._int(
            token_event.metadata.get("auto_compact_token_limit") if token_event else None
        )
        auto_expected = bool(
            auto_limit is not None
            and state.token_used is not None
            and state.token_used >= auto_limit
        )
        last_semantic_at = pulse.last_semantic_at
        last_semantic_kind = pulse.last_semantic_kind
        last_semantic_source = pulse.last_semantic_source
        if semantic and (last_semantic_at is None or semantic.timestamp >= last_semantic_at):
            last_semantic_at = semantic.timestamp
            last_semantic_kind = semantic.kind
            last_semantic_source = semantic.source
        evidence = [
            (
                last_semantic_at,
                last_semantic_source or "protocol",
                EVENT_LABELS.get(last_semantic_kind, last_semantic_kind),
            ),
            (pulse.last_rollout_growth_at, "rollout", "rollout 文件增长"),
            (pulse.last_process_activity_at, "process", pulse.process_activity.detail),
            (pulse.last_network_progress_at, "network", "TCP RX/TX/ACK 有进展"),
            (pulse.last_log_activity_at, "log", "structured log 有新记录"),
        ]
        available: list[tuple[float, str, str]] = [
            (float(observed_at), source, detail)
            for observed_at, source, detail in evidence
            if observed_at is not None
        ]
        latest = max(available, key=lambda item: float(item[0])) if available else None
        return replace(
            pulse,
            sampled_at=pulse.sampled_at or now,
            turn_started_at=turn_start.timestamp if turn_start else pulse.turn_started_at,
            phase_started_at=state.phase_since or pulse.phase_started_at,
            last_transition_at=state.phase_since or pulse.last_transition_at,
            last_semantic_at=last_semantic_at,
            last_semantic_kind=last_semantic_kind,
            last_semantic_source=last_semantic_source,
            last_evidence_at=float(latest[0]) if latest else pulse.last_evidence_at,
            last_evidence_source=str(latest[1]) if latest else pulse.last_evidence_source,
            last_evidence_detail=str(latest[2]) if latest else pulse.last_evidence_detail,
            auto_compact_expected=auto_expected,
            auto_compact_reason=(
                f"context {state.token_used} 已达到 auto compact boundary {auto_limit}"
                if auto_expected
                else ""
            ),
        )
