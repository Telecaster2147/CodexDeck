"""Source clock adjudication and compaction tracking."""

from __future__ import annotations

from codexdeck.models import CompactionSummary, SessionIdentity
from codexdeck.state_kinds import CLOCK_POLICIES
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
