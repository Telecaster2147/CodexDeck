"""Protocol timestamps, event construction and unknown payloads."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from codexdeck.config import EVENT_LABELS
from codexdeck.models import Confidence, FailureInfo, NormalizedEvent, UnparsedPayload
from codexdeck.utils import message_text, redact_sensitive, redact_structured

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


def _attention_event(
    timestamp: float,
    payload: dict[str, Any],
    source_id: str,
    turn_id: str,
    state: str,
) -> NormalizedEvent:
    questions = payload.get("questions")
    question = questions[0] if isinstance(questions, list) and questions else {}
    question = question if isinstance(question, dict) else {}
    request = payload.get("request")
    request = request if isinstance(request, dict) else {}
    command = payload.get("command")
    if isinstance(command, list):
        command = " ".join(str(part) for part in command)
    message = str(
        payload.get("reason")
        or question.get("question")
        or request.get("message")
        or payload.get("message")
        or command
        or ""
    )
    request_id = str(payload.get("approval_id") or payload.get("id") or "")
    call_id = str(payload.get("call_id") or "")
    metadata = {
        "attention_state": state,
        "request_id": request_id,
        "call_id": call_id,
        "command": redact_sensitive(str(command or "")),
        "cwd": redact_sensitive(str(payload.get("cwd") or "")),
        "server_name": str(payload.get("server_name") or ""),
        "question_count": len(questions) if isinstance(questions, list) else 0,
        "mode": str(request.get("mode") or payload.get("mode") or ""),
    }
    return _event(
        timestamp,
        "ACTION_REQUIRED",
        message,
        source="rollout",
        source_id=source_id,
        turn_id=turn_id,
        metadata=metadata,
    )


def _unparsed_event(
    timestamp: float,
    record_type: str,
    item_type: str,
    payload: dict[str, Any],
    source_id: str,
    turn_id: str,
) -> NormalizedEvent:
    serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    cleaned = json.dumps(
        redact_structured(payload),
        ensure_ascii=False,
        sort_keys=True,
        default=str,
    )
    retained = cleaned[:MAX_DIAGNOSTIC_PAYLOAD_CHARS]
    dropped_chars = len(cleaned) - len(retained)
    limit = 240
    unparsed = UnparsedPayload(
        f"{record_type}:{item_type or 'unknown'}",
        len(serialized),
        hashlib.sha256(serialized.encode("utf-8")).hexdigest(),
        cleaned[:limit],
        len(cleaned) > limit,
    )
    semantic_scope = _unknown_semantic_scope(record_type, item_type, payload)
    return _event(
        timestamp,
        "UNPARSED_PAYLOAD",
        f"{unparsed.source_type} · {unparsed.length} chars · {unparsed.sha256[:10]}",
        source="rollout",
        source_id=source_id,
        turn_id=turn_id,
        confidence=Confidence.LOW,
        complete=False,
        metadata={
            "diagnostic_payload": retained,
            "diagnostic_payload_dropped_chars": dropped_chars,
            "diagnostic_redaction": "best_effort_known_formats",
            "semantic_scope": semantic_scope,
        },
        unparsed=unparsed,
    )


def _unknown_semantic_scope(
    record_type: str,
    item_type: str,
    payload: dict[str, Any],
) -> str:
    """Classify unknown records without retaining arbitrary payload content."""

    name = item_type.casefold().replace("-", "_").replace(".", "_")
    if any(
        token in name for token in ("approval", "permission", "elicitation", "user_input", "auth")
    ):
        return "attention"
    if any(token in name for token in ("exec", "shell", "command", "tool", "patch", "terminal")):
        return "terminal"
    if any(
        token in name
        for token in (
            "phase",
            "turn",
            "task",
            "response",
            "model",
            "compact",
            "stream",
            "started",
            "completed",
            "failed",
            "aborted",
        )
    ):
        return "lifecycle"
    if record_type == "response_item" and any(
        key in payload for key in ("call_id", "process_id", "command", "tool_name")
    ):
        return "terminal"
    if any(key in payload for key in ("approval_id", "permissions", "elicitation")):
        return "attention"
    if "phase" in payload:
        return "lifecycle"
    return "auxiliary"
