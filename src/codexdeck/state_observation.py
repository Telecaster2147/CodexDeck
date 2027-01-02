"""Observation freshness, silence classification and timeout alerts."""

from __future__ import annotations

from dataclasses import replace

from codexdeck.codex.event_metadata import comparable_context_scope, token_count
from codexdeck.config import (
    ALERT_HTTP_RESPONSE,
    ALERT_KEEPALIVE_ONLY,
    ALERT_POST_TOOL,
    ALERT_PRE_REQUEST,
    ALERT_THRESHOLDS,
    EVENT_LABELS,
)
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
        boundary = cls._latest(events, "TOKEN_USAGE", "COMPACT_COMPLETED", "MODEL_CONFIG")
        metadata = boundary.metadata if boundary and boundary.kind == "TOKEN_USAGE" else {}
        auto_limit = token_count(metadata.get("auto_compact_token_limit"))
        context = token_count(metadata.get("context_tokens"))
        # Body-only limits need a prefix length that rollout usage does not supply.
        auto_expected = (
            comparable_context_scope(metadata.get("auto_compact_token_limit_scope", ""))
            and auto_limit is not None
            and auto_limit > 0
            and context is not None
            and context >= auto_limit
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
                f"context {context} 已达到 auto compact boundary {auto_limit}"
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
        if state.resting_until is not None and now < state.resting_until:
            return SilenceAssessment(
                SilenceState.NORMAL,
                "clock.sleep 正在计划等待",
                now,
                semantic_at,
                pulse.last_evidence_at,
                "info",
                Provenance("rollout", Confidence.MEDIUM, derived=True),
            )
        if state.resting_until is not None:
            silence_age = max(0.0, now - state.resting_until)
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
        phase_since = max(state.phase_since or semantic_at, state.resting_until or semantic_at)
        phase_age = max(0.0, now - phase_since)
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

    def _derive_alert(
        self,
        state: SessionHealth,
        events: list[NormalizedEvent],
        now: float,
    ) -> None:
        turn_start = self._latest(events, "TURN_STARTED")
        request = self._latest(events, "REQUEST_SENT")
        response = self._latest(events, "RESPONSE_STARTED")
        model = self._latest(
            events,
            "MODEL_PROGRESS",
            "REASONING_SUMMARY",
            "PLAN_UPDATED",
            "TOOL_RUNNING",
            "FILE_CHANGE_APPLIED",
            "FILE_CHANGE_FAILED",
            "TURN_COMPLETED",
            "TURN_FAILED",
        )
        tool_done = self._latest(events, "TOOL_COMPLETED")
        keepalive = self._latest(events, "KEEPALIVE")
        request_progress = self._latest(
            events,
            "REQUEST_SENT",
            "RESPONSE_STARTED",
            "MODEL_PROGRESS",
            "REASONING_SUMMARY",
            "PLAN_UPDATED",
            "TOOL_RUNNING",
            "TOOL_COMPLETED",
            "FILE_CHANGE_APPLIED",
            "FILE_CHANGE_FAILED",
            "COMPACTING",
            "COMPACT_COMPLETED",
        )
        alert = ""
        since = 0.0
        reason = ""
        if turn_start and not request_progress:
            alert, since, reason = (
                ALERT_PRE_REQUEST,
                turn_start.timestamp,
                "turn 已开始但尚未进入模型请求",
            )
        elif request and (not response or response.timestamp < request.timestamp):
            alert = ALERT_HTTP_RESPONSE
            since = request.timestamp
            reason = "请求已发出但尚未收到 response.created"
        elif (
            tool_done
            and response
            and response.timestamp > tool_done.timestamp
            and (not model or model.timestamp < response.timestamp)
        ):
            alert, since, reason = (
                ALERT_POST_TOOL,
                response.timestamp,
                "工具结果返回后没有新的模型进展",
            )
        elif response:
            last_semantic = model or response
            if keepalive and keepalive.timestamp > last_semantic.timestamp:
                alert = ALERT_KEEPALIVE_ONLY
                since = last_semantic.timestamp
                reason = "持续收到 keepalive，但没有模型语义进展"
        if not alert:
            return
        age = max(0, int(now - max(since, state.resting_until or since)))
        warning, severe = ALERT_THRESHOLDS[alert]
        if age >= warning:
            state.alert = alert
            state.alert_level = "严重" if age >= severe else "警告"
            state.alert_reason = reason
            state.alert_age_seconds = age
