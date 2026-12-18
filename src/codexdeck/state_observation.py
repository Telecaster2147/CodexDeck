"""Observation freshness, silence classification and timeout alerts."""

from __future__ import annotations

from dataclasses import replace

from codexdeck.config import EVENT_LABELS
from codexdeck.models import (
    Confidence,
    LifecycleState,
    NormalizedEvent,
    ObservationPulse,
    Provenance,
    SessionHealth,
    SilenceAssessment,
    SilenceState,
)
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

    @staticmethod
    def _silence_assessment(state: SessionHealth, now: float) -> SilenceAssessment:
        pulse = state.observation
        semantic_at = pulse.last_semantic_at or state.phase_since
        if (
            state.lifecycle
            in {
                LifecycleState.IDLE,
                LifecycleState.COMPLETED,
                LifecycleState.FAILED,
                LifecycleState.ABORTED,
            }
            or semantic_at is None
        ):
            return SilenceAssessment(assessed_at=now)
        silence_age = max(0.0, now - semantic_at)
        evidence_age = (
            max(0.0, now - pulse.last_evidence_at) if pulse.last_evidence_at is not None else None
        )
        if pulse.collector_stale:
            return SilenceAssessment(
                SilenceState.OBSERVER_BLIND,
                pulse.collector_stale_reason or "监测证据不足",
                now,
                semantic_at,
                pulse.last_evidence_at,
                "warning",
                Provenance("collector-health", Confidence.HIGH, derived=True, complete=False),
            )
        if silence_age < 30:
            return SilenceAssessment(
                SilenceState.NORMAL,
                "最近仍有语义事件",
                now,
                semantic_at,
                pulse.last_evidence_at,
                "info",
            )
        recent_activity = evidence_age is not None and evidence_age <= 10
        if recent_activity and pulse.last_evidence_at and pulse.last_evidence_at > semantic_at:
            return SilenceAssessment(
                SilenceState.QUIET_ACTIVE,
                "暂无新语义事件，但进程仍有可观察活动",
                now,
                semantic_at,
                pulse.last_evidence_at,
                "info",
                Provenance(
                    pulse.last_evidence_source or "observation",
                    Confidence.MEDIUM,
                    derived=True,
                ),
            )
        if (
            state.lifecycle == LifecycleState.WAITING_RESPONSE
            and state.network.state.value == "IDLE"
            and not pulse.process_activity.active
            and silence_age >= 30
        ):
            return SilenceAssessment(
                SilenceState.WAITING_UPSTREAM,
                "正在等待上游响应",
                now,
                semantic_at,
                pulse.last_evidence_at,
                "info",
                Provenance("state-machine", Confidence.MEDIUM, derived=True),
            )
        thresholds: dict[LifecycleState, float] = {
            LifecycleState.STARTING: 60,
            LifecycleState.WAITING_RESPONSE: 90,
            LifecycleState.GENERATING: 120,
            LifecycleState.RUNNING_TOOL: 90,
            LifecycleState.COMPACTING: 120,
        }
        threshold = thresholds.get(state.lifecycle, 120)
        if pulse.silence_baseline_samples >= 3 and pulse.silence_p95_seconds is not None:
            threshold = max(threshold, pulse.silence_p95_seconds * 1.5)
        phase_age = max(0.0, now - (state.phase_since or semantic_at))
        if phase_age >= threshold and pulse.quiet_full_samples >= 2:
            severe_thresholds: dict[LifecycleState, float] = {
                LifecycleState.STARTING: 180,
                LifecycleState.WAITING_RESPONSE: 180,
                LifecycleState.GENERATING: 300,
                LifecycleState.RUNNING_TOOL: 240,
                LifecycleState.COMPACTING: 300,
            }
            severe_threshold = severe_thresholds.get(state.lifecycle, 300)
            if pulse.silence_baseline_samples >= 3 and pulse.silence_p95_seconds is not None:
                severe_threshold = max(severe_threshold, pulse.silence_p95_seconds * 3)
            return SilenceAssessment(
                SilenceState.STALL_SUSPECT,
                "疑似停滞，连续采样未发现 rollout、process、network 或 log 活动",
                now,
                semantic_at,
                pulse.last_evidence_at,
                "severe" if phase_age >= severe_threshold else "warning",
                Provenance("silence-assessment", Confidence.MEDIUM, derived=True),
            )
        if silence_age >= 30:
            return SilenceAssessment(
                SilenceState.QUIET_UNKNOWN,
                "内部阶段暂时不可见",
                now,
                semantic_at,
                pulse.last_evidence_at,
                "info",
                Provenance("silence-assessment", Confidence.LOW, derived=True),
            )
        return SilenceAssessment(
            SilenceState.NORMAL,
            "语义事件暂时安静",
            now,
            semantic_at,
            pulse.last_evidence_at,
            "info",
        )
