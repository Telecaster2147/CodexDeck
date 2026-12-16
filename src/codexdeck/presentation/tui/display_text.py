"""Extract readable prose from event details before rendering the dashboard."""

from __future__ import annotations

import json
import re

from codexdeck.utils import redact_sensitive

_STRUCTURED_START = re.compile(r"""\{\s*["']|\[\s*[{"']""")
_RETRY_ATTEMPT = re.compile(r"retrying[^\n]*?\((\d+)/(\d+)\b", re.IGNORECASE)
_RETRY_REASON = re.compile(
    r"sampling_error=(.*?)(?=\s+(?:turn_id|retries|max_retries)=|$)", re.IGNORECASE
)
_MESSAGE_FIELD = re.compile(r'"(?:message|detail|reason)"\s*:\s*("(?:[^"\\]|\\.)*")')


def _message(value: object, depth: int = 0) -> str:
    if isinstance(value, str):
        return value
    if depth >= 6:
        return ""
    if isinstance(value, list):
        return next((message for item in value if (message := _message(item, depth + 1))), "")
    if not isinstance(value, dict):
        return ""
    for key in (
        "message", "error", "detail", "reason", "text", "status_details",
        "response", "body", "data", "errors",
    ):
        message = _message(value.get(key), depth + 1)
        if message:
            return message
    return ""


def readable_detail(value: object) -> str:
    """Keep human-readable messages and omit structured diagnostic fragments."""
    text = _message(value) if isinstance(value, (dict, list)) else str(value or "")
    return _readable_detail(text.strip(), depth=0)


def _readable_detail(text: str, depth: int) -> str:
    if depth >= 4:
        return ""
    if text.startswith("```"):
        fence, _, text = text.partition("\n")
        if fence.strip().lower() not in {"```", "```json"}:
            return ""
        text = text.strip()
        if not text.startswith(("{", "[")):
            return ""
    match = _STRUCTURED_START.search(text)
    if match or text.startswith(("{", "[")):
        start = match.start() if match and not text.startswith(("{", "[")) else 0
        prefix = text[:start].rstrip(" ·|:;,")
        try:
            decoded, _ = json.JSONDecoder().raw_decode(text, start)
        except (ValueError, RecursionError):
            # Stored details can be clipped after a complete message field.
            field = _MESSAGE_FIELD.search(text, start)
            if field:
                try:
                    return _readable_detail(json.loads(field[1]).strip(), depth + 1)
                except ValueError:
                    pass
            if match or text.startswith("{"):
                return redact_sensitive(prefix)
        else:
            if isinstance(decoded, (dict, list)):
                message = _message(decoded).strip()
                return _readable_detail(message, depth + 1) or redact_sensitive(prefix)
    match = _STRUCTURED_START.search(text)
    if match:
        text = text[:match.start()].rstrip(" ·|:;,")
    return redact_sensitive(text)


def reconnect_detail(value: object, *, include_message: bool = False) -> str:
    text = str(value or "")
    attempt = _RETRY_ATTEMPT.search(text)
    if attempt:
        status = f"重试 {attempt[1]}/{attempt[2]}"
    elif "idle timeout waiting for sse" in text.lower():
        status = "响应超时"
    elif "stream disconnected" in text.lower():
        status = "连接已断开"
    else:
        return "连接正在重试" if include_message else readable_detail(text)
    if include_message:
        reason = _RETRY_REASON.search(text)
        if reason:
            message = readable_detail(reason.group(1))
            if message:
                return f"{status} · {message}"
        if match := _STRUCTURED_START.search(text):
            message = readable_detail(text[match.start():])
            if message:
                return f"{status} · {message}"
    return status
