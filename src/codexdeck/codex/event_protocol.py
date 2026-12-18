"""Protocol timestamps, event construction and unknown payloads."""

from __future__ import annotations

import re
from typing import Any

from codexdeck.config import EVENT_LABELS
from codexdeck.models import Confidence, FailureInfo, NormalizedEvent, UnparsedPayload
from codexdeck.utils import message_text, redact_sensitive

COMPACT_COMMAND = re.compile(r"^/compact(?:\s+.*)?$", re.IGNORECASE)


MAX_DIAGNOSTIC_PAYLOAD_CHARS = 4 * 1024


def turn_item_type(item: dict[str, Any]) -> str:
    """Accept Rust TurnItem variant names and existing snake_case records."""
    name = str(item.get("type") or "")
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).lower()


def _event(
    timestamp: float,
    kind: str,
    detail: str = "",
    *,
    source: str,
    source_id: str,
    turn_id: str = "",
    confidence: Confidence = Confidence.HIGH,
    failure: FailureInfo | None = None,
    derived: bool = False,
    complete: bool = True,
    metadata: dict[str, Any] | None = None,
    unparsed: UnparsedPayload | None = None,
) -> NormalizedEvent:
    cleaned = redact_sensitive(detail)
    if kind != "TURN_FAILED" and len(cleaned) > 480:
        cleaned = cleaned[:479] + "…"
    return NormalizedEvent(
        timestamp=timestamp,
        kind=kind,
        summary=EVENT_LABELS.get(kind, kind),
        detail=cleaned,
        source=source,
        confidence=confidence,
        turn_id=turn_id,
        source_id=source_id,
        failure=failure,
        derived=derived,
        complete=complete,
        metadata=metadata or {},
        unparsed=unparsed,
    )


def is_compact_command(payload: dict[str, Any]) -> bool:
    """Return whether a user-message payload is an explicit compact command."""

    text = str(payload.get("message") or message_text(payload) or "").strip()
    return bool(COMPACT_COMMAND.fullmatch(text))
