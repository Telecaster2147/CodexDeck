"""Shared state labels, source coverage and collector diagnostics."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class StringEnum(str, Enum):
    """Python 3.10 compatible string enum."""

    def __str__(self) -> str:
        return self.value


class LifecycleState(StringEnum):
    IDLE = "IDLE"
    STARTING = "STARTING"
    WAITING_RESPONSE = "WAITING_RESPONSE"
    GENERATING = "GENERATING"
    RUNNING_TOOL = "RUNNING_TOOL"
    COMPACTING = "COMPACTING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    ABORTED = "ABORTED"


class RecoveryState(StringEnum):
    NONE = "NONE"
    SUSPECT = "SUSPECT"
    RECONNECTING = "RECONNECTING"
    TRANSPORT_FALLBACK = "TRANSPORT_FALLBACK"
    RECOVERED = "RECOVERED"


class AttentionState(StringEnum):
    NONE = "NONE"
    APPROVAL = "APPROVAL"
    PERMISSIONS = "PERMISSIONS"
    USER_INPUT = "USER_INPUT"
    MCP_ELICITATION = "MCP_ELICITATION"
    AUTH_ELICITATION = "AUTH_ELICITATION"


class AlertStatus(StringEnum):
    OPENED = "OPENED"
    ESCALATED = "ESCALATED"
    RESOLVED = "RESOLVED"


class NetworkState(StringEnum):
    UNKNOWN = "UNKNOWN"
    IDLE = "IDLE"
    ACTIVE = "ACTIVE"
    SUSPECT = "SUSPECT"
    STALLED = "STALLED"
    CLOSED = "CLOSED"


class SilenceState(StringEnum):
    NORMAL = "NORMAL"
    QUIET_ACTIVE = "QUIET_ACTIVE"
    WAITING_UPSTREAM = "WAITING_UPSTREAM"
    QUIET_UNKNOWN = "QUIET_UNKNOWN"
    STALL_SUSPECT = "STALL_SUSPECT"
    OBSERVER_BLIND = "OBSERVER_BLIND"


class Confidence(StringEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


@dataclass(frozen=True)
class AxisCompleteness:
    axis: str
    complete: bool = True
    confidence: Confidence = Confidence.HIGH
    reason: str = "连续证据可用"
    baseline_kind: str = "continuous"
    baseline_at: float | None = None
    evidence: tuple[str, ...] = ()


@dataclass(frozen=True)
class SessionCompleteness:
    lifecycle: AxisCompleteness = field(default_factory=lambda: AxisCompleteness("lifecycle"))
    attention: AxisCompleteness = field(default_factory=lambda: AxisCompleteness("attention"))
    failure_recovery: AxisCompleteness = field(
        default_factory=lambda: AxisCompleteness("failure_recovery")
    )
    terminal_ownership: AxisCompleteness = field(
        default_factory=lambda: AxisCompleteness("terminal_ownership")
    )
    network: AxisCompleteness = field(default_factory=lambda: AxisCompleteness("network"))
    silence: AxisCompleteness = field(default_factory=lambda: AxisCompleteness("silence"))

    @property
    def incomplete_axes(self) -> tuple[str, ...]:
        return tuple(
            item.axis
            for item in (
                self.lifecycle,
                self.attention,
                self.failure_recovery,
                self.terminal_ownership,
                self.network,
                self.silence,
            )
            if not item.complete
        )


@dataclass(frozen=True)
class EvidenceCoverage:
    observed_at: float
    source_epoch: str = ""
    bootstrap_truncated: bool = False
    gap_count: int = 0
    generation_changed: bool = False
    copy_truncated: bool = False
    stream_uncertainty_count: int = 0
    backlog_pending: bool = False
    terminal_probe_complete: bool | None = None
    network_probe_complete: bool | None = None
    silence_probe_complete: bool | None = None


class CapabilityMode(StringEnum):
    DIRECT = "direct"
    DERIVED = "derived"
    UNAVAILABLE = "unavailable"


class TerminalCapability(StringEnum):
    FILE_TAIL = "FILE_TAIL"
    POLL_TRANSCRIPT = "POLL_TRANSCRIPT"
    FINAL_TRANSCRIPT = "FINAL_TRANSCRIPT"
    METADATA_ONLY = "METADATA_ONLY"


RUNNING_TERMINAL_STATUSES = frozenset({"running", "in_progress"})


@dataclass(frozen=True)
class Provenance:
    source: str
    confidence: Confidence = Confidence.HIGH
    derived: bool = False
    complete: bool = True


@dataclass(frozen=True)
class UnparsedPayload:
    source_type: str
    length: int
    sha256: str
    preview: str
    truncated: bool = False


@dataclass(frozen=True)
class CapabilityStatus:
    mode: CapabilityMode = CapabilityMode.UNAVAILABLE
    source: str = ""
    confidence: Confidence = Confidence.LOW

    @property
    def available(self) -> bool:
        return self.mode != CapabilityMode.UNAVAILABLE
