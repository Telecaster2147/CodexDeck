"""Source clock adjudication and compaction tracking."""

from __future__ import annotations

import hashlib
import math
from dataclasses import replace
from typing import Any

from codexdeck.codex.event_metadata import token_count
from codexdeck.models import (
    CompactionEvidence,
    CompactionSummary,
    Confidence,
    NormalizedEvent,
    SessionIdentity,
)
from codexdeck.state_kinds import CLOCK_CLEAR_KINDS, CLOCK_POLICIES
from codexdeck.state_summaries import SummaryDerivationMixin


class IngestionMixin(SummaryDerivationMixin):
    """Source clock adjudication and compaction tracking."""

    clock_state: dict[str | SessionIdentity, dict[str, tuple[float, float, float]]]
    clock_sequence: int
    clock_observed_at: dict[str | SessionIdentity, float]
    clock_decision_at: dict[str | SessionIdentity, float]
    compactions: dict[str | SessionIdentity, list[CompactionSummary]]

    @staticmethod
    def _clock_policy(source: str) -> tuple[float, float, str]:
        for prefix, policy in CLOCK_POLICIES.items():
            if source.startswith(prefix):
                return policy
        return 30.0, 30.0, "external_wall_clock"

    def _adjudicate_clock(
        self,
        key: str | SessionIdentity,
        event: NormalizedEvent,
    ) -> NormalizedEvent:
        source_timestamp = event.source_timestamp or event.timestamp
        self.clock_sequence += 1
        observed_at = event.observed_at
        future_tolerance, rollback_tolerance, clock_domain = self._clock_policy(event.source)
        if observed_at is None:
            return replace(
                event,
                source_timestamp=source_timestamp,
                adjudicated_at=event.timestamp,
                clock_domain=clock_domain,
                clock_trust=Confidence.MEDIUM,
                clock_sequence=self.clock_sequence,
            )

        previous_observed = self.clock_observed_at.get(key)
        logical_observed = observed_at
        reasons: list[str] = []
        if previous_observed is not None and observed_at < previous_observed - 1.0:
            logical_observed = previous_observed + 0.000001
            reasons.append("observer_wall_clock_rollback")
        self.clock_observed_at[key] = max(previous_observed or observed_at, logical_observed)

        last_source, _, last_decision = self.clock_state[key].get(
            clock_domain,
            (float("-inf"), float("-inf"), float("-inf")),
        )
        global_decision = self.clock_decision_at.get(key, float("-inf"))
        invalid = not math.isfinite(source_timestamp) or source_timestamp <= 0
        future = not invalid and source_timestamp > observed_at + future_tolerance
        rollback = (
            not invalid
            and math.isfinite(last_source)
            and source_timestamp < last_source - rollback_tolerance
        )
        if invalid:
            reasons.append("invalid_source_timestamp")
        if future:
            reasons.append(f"future_source_timestamp_gt_{future_tolerance:g}s")
        if rollback:
            reasons.append(f"source_clock_rollback_gt_{rollback_tolerance:g}s")

        if reasons and event.kind in CLOCK_CLEAR_KINDS:
            decision = max(logical_observed, global_decision + 0.000001)
        elif rollback or "observer_wall_clock_rollback" in reasons:
            decision = (
                min(source_timestamp, global_decision - 0.000001)
                if math.isfinite(global_decision)
                else source_timestamp
            )
        elif invalid or future:
            decision = logical_observed
        else:
            decision = min(source_timestamp, logical_observed)
            if math.isfinite(last_source) and source_timestamp >= last_source:
                decision = max(decision, last_decision + 0.000001)

        if not invalid and not future and (not rollback or event.kind in CLOCK_CLEAR_KINDS):
            next_source = source_timestamp
        else:
            next_source = last_source
        self.clock_state[key][clock_domain] = (
            next_source,
            logical_observed,
            max(last_decision, decision),
        )
        self.clock_decision_at[key] = max(global_decision, decision)
        return replace(
            event,
            timestamp=decision,
            source_timestamp=source_timestamp,
            adjudicated_at=decision,
            clock_domain=clock_domain,
            clock_trust=Confidence.LOW if reasons else Confidence.HIGH,
            clock_uncertain=bool(reasons),
            clock_reason=",".join(reasons),
            clock_sequence=self.clock_sequence,
        )

    def _record_compaction(self, key: str | SessionIdentity, event: NormalizedEvent) -> None:
        metadata = event.metadata
        context_tokens = token_count(metadata.get("context_tokens"))
        context_window = token_count(metadata.get("context_window"))
        auto_compact_token_limit = token_count(metadata.get("auto_compact_token_limit"))
        trigger = str(metadata.get("trigger") or "")
        history = self.compactions[key]
        edge = {
            "COMPACT_REQUESTED": "requested",
            "COMPACT_CANDIDATE": "candidate",
            "COMPACTING": "started",
            "COMPACT_PROGRESS": "progress",
            "COMPACT_COMPLETED": "completed",
            "COMPACT_FAILED": "failed",
            "TURN_FAILED": "failed",
            "COMPACT_ABORTED": "aborted",
            "TURN_ABORTED": "aborted",
        }[event.kind]
        if history and edge in {"requested", "candidate", "started", "progress"}:
            latest_terminal_at = history[-1].terminal_at
            source_time = event.source_timestamp or event.timestamp
            if latest_terminal_at is not None and source_time <= latest_terminal_at:
                return
        evidence = CompactionEvidence(
            edge=edge,
            timestamp=event.timestamp,
            source=event.source,
            observed_at=event.observed_at,
            confidence=event.confidence,
            direct=not event.derived,
            detail=event.detail or event.summary,
            parse_validity=event.parse_validity,
            source_authenticity=event.source_authenticity,
            identity_binding=event.identity_binding,
            semantic_confidence=event.semantic_confidence,
            binding_evidence=event.binding_evidence,
        )
        current = next(
            (
                item
                for item in reversed(history)
                if item.status not in {"completed", "failed", "aborted", "dismissed"}
                and (not event.turn_id or not item.turn_id or item.turn_id == event.turn_id)
            ),
            None,
        )
        if current is None and history and edge in {"completed", "failed", "aborted"}:
            latest = history[-1]
            terminal_at = latest.terminal_at
            if (
                latest.status == edge
                and terminal_at is not None
                and abs(terminal_at - event.timestamp) <= 1.0
            ):
                current = latest
        if current is None:
            operation_id = hashlib.sha256(
                f"{key}:{event.turn_id}:{trigger}:{edge}:{event.timestamp}".encode()
            ).hexdigest()[:16]
            current = CompactionSummary(
                operation_id=operation_id,
                trigger=trigger or "unknown",
                turn_id=event.turn_id,
            )
            history.append(current)
        evidence_items = list(current.evidence)
        if not any(
            item.edge == evidence.edge
            and item.source == evidence.source
            and abs(item.timestamp - evidence.timestamp) <= 0.001
            for item in evidence_items
        ):
            evidence_items.append(evidence)
        confidence_rank = {Confidence.LOW: 0, Confidence.MEDIUM: 1, Confidence.HIGH: 2}
        confidence = max(
            (item.confidence for item in evidence_items),
            key=confidence_rank.__getitem__,
            default=event.confidence,
        )
        updates: dict[str, Any] = {
            "trigger": trigger or current.trigger or "unknown",
            "turn_id": event.turn_id or current.turn_id,
            "source": current.source or event.source,
            "confidence": confidence,
            "context_tokens": context_tokens if context_tokens is not None else current.context_tokens,
            "context_window": context_window if context_window is not None else current.context_window,
            "auto_compact_token_limit": (
                auto_compact_token_limit if auto_compact_token_limit is not None else current.auto_compact_token_limit
            ),
            "reconstructed": current.reconstructed or bool(metadata.get("reconstructed")),
            "evidence": tuple(sorted(evidence_items, key=lambda item: item.timestamp)),
        }
        if edge == "requested":
            updates.update(
                status="requested",
                requested_at=min(
                    value for value in (current.requested_at, event.timestamp) if value is not None
                ),
            )
        elif edge == "candidate":
            updates.update(status="candidate", started_at=current.started_at or event.timestamp)
        elif edge == "started":
            started_at = min(
                value for value in (current.started_at, event.timestamp) if value is not None
            )
            updates.update(status="running", started_at=started_at)
        elif edge == "progress":
            updates.update(
                status=current.status,
                retry_count=current.retry_count + int(bool(metadata.get("retry"))),
            )
        elif edge == "completed":
            updates.update(
                status="completed",
                completed_at=event.timestamp,
                context_tokens_after=token_count(metadata.get("context_tokens_after")),
            )
        elif edge == "failed":
            updates.update(status="failed", failed_at=event.timestamp, failure=event.failure)
        else:
            updates.update(status="aborted", aborted_at=event.timestamp)
        history[history.index(current)] = replace(current, **updates)
        if len(history) > 20:
            del history[:-20]

    def observe_compaction(
        self,
        key: str | SessionIdentity,
        *,
        timestamp: float,
        source: str,
        detail: str,
        turn_id: str = "",
    ) -> bool:
        """Attach low-level progress evidence without appending a timeline event."""

        history = self.compactions.get(key, [])
        if not history or history[-1].status not in {"requested", "candidate", "running"}:
            return False
        self._record_compaction(
            key,
            NormalizedEvent(
                timestamp=timestamp,
                kind="COMPACT_PROGRESS",
                summary="compact 活动证据",
                detail=detail,
                source=source,
                confidence=Confidence.MEDIUM,
                turn_id=turn_id or history[-1].turn_id,
                source_id=f"compact-progress:{source}:{timestamp}",
                derived=True,
                observed_at=timestamp,
            ),
        )
        return True
