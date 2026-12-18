"""Shared state labels, source coverage and collector diagnostics."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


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


@dataclass(frozen=True)
class ProtocolCapabilities:
    turn_timing: CapabilityStatus = field(default_factory=CapabilityStatus)
    item_timing: CapabilityStatus = field(default_factory=CapabilityStatus)
    tool_timing: CapabilityStatus = field(default_factory=CapabilityStatus)
    token_usage: CapabilityStatus = field(default_factory=CapabilityStatus)
    rate_limits: CapabilityStatus = field(default_factory=CapabilityStatus)
    collab_status: CapabilityStatus = field(default_factory=CapabilityStatus)
    subagent_path: CapabilityStatus = field(default_factory=CapabilityStatus)
    action_required: CapabilityStatus = field(default_factory=CapabilityStatus)


@dataclass(frozen=True)
class CommandExecutionSummary:
    command_name: str = ""
    complete: bool = False
    reason: str = ""
    exit_code: int | None = None
    duration_seconds: float = 0.0
    stdout_bytes_read: int = 0
    stdout_bytes_retained: int = 0
    stdout_bytes_filtered: int = 0
    stderr_bytes_read: int = 0
    stderr_bytes_retained: int = 0
    stdout_lines_read: int = 0
    stderr_lines_read: int = 0
    records_retained: int = 0
    records_filtered: int = 0
    records_dropped: int = 0


@dataclass(frozen=True)
class CollectorHealth:
    name: str
    duration_seconds: float = 0.0
    last_success_at: float | None = None
    stale_age_seconds: float | None = None
    consecutive_failures: int = 0
    error: str = ""
    budget_exceeded: bool = False
    command: CommandExecutionSummary | None = None


@dataclass(frozen=True)
class ObserverHealth:
    sample_kind: str = "full"
    scheduled_at: float | None = None
    started_at: float | None = None
    completed_at: float | None = None
    duration_seconds: float = 0.0
    scheduling_lag_seconds: float = 0.0
    event_loop_lag_seconds: float = 0.0
    snapshot_age_seconds: float = 0.0
    worker_in_flight_age_seconds: float = 0.0
    last_success_at: float | None = None
    skipped_ticks: int = 0
    coalesced_ticks: int = 0
    consecutive_overdue: int = 0
    degraded: bool = False
    reason: str = ""


@dataclass(frozen=True)
class DiagnosticParameter:
    name: str
    value: str | int | float | bool | None


@dataclass(frozen=True)
class Diagnostic:
    code: str
    severity: str
    domain: str
    source: str
    observed_at: float | None
    privacy_class: str
    parameters: tuple[DiagnosticParameter, ...]
    message_key: str
    recovery_state: str = "active"


class AdapterStatus(StringEnum):
    PRESENT = "present"
    ABSENT = "absent"
    UNSUPPORTED = "unsupported"
    FAILED = "failed"
    INCOMPLETE = "incomplete"


@dataclass(frozen=True)
class AdapterResult:
    status: AdapterStatus
    source: str
    observed_at: float
    error_code: str = ""
    partial_count: int = 0
    complete: bool = False
    value: Any = field(default=None, metadata={"public": False})


@dataclass(frozen=True)
class EvidenceObservation:
    source: str
    observed_from: float | None = None
    observed_to: float | None = None
    sample_generation: int = 0
    valid_through: float | None = None
    stale_age_seconds: float | None = None
    complete: bool = False


@dataclass(frozen=True)
class SnapshotTemporalCut:
    kind: str = "composite_interval"
    sample_generation: int = 0
    observed_from: float | None = None
    observed_to: float | None = None
    max_source_skew_seconds: float = 0.0
    actual_source_skew_seconds: float = 0.0
    coherent: bool = True
    reason: str = ""
    sources: tuple[EvidenceObservation, ...] = ()


@dataclass(frozen=True)
class EventTelemetrySummary:
    total_events: int = 0
    observed_events: int = 0
    unparsed_events: int = 0
    unknown_rate: float = 0.0
    observation_p50_seconds: float | None = None
    observation_p95_seconds: float | None = None
    rendered_events: int = 0
    render_p50_seconds: float | None = None
    render_p95_seconds: float | None = None
    dedupe_filter_bits_set: int = 0
    dedupe_filter_capacity_bits: int = 0
    dedupe_filter_fill_ratio: float = 0.0
    dedupe_filter_matches: int = 0
    dedupe_filter_degraded_drops: int = 0
    dedupe_filter_degraded: bool = False
    stale_stream_generation_dropped: int = 0
    stream_identity_limit_dropped: int = 0
    stream_generation_advances: int = 0
