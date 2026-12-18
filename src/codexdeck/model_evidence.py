"""Shared state labels, source coverage and collector diagnostics."""

from __future__ import annotations

from dataclasses import dataclass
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
