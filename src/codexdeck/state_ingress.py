"""Source clock adjudication and compaction tracking."""

from __future__ import annotations

import math
from dataclasses import replace

from codexdeck.models import CompactionSummary, Confidence, NormalizedEvent, SessionIdentity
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
