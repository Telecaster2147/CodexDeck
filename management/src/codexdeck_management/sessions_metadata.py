"""Byte-preserving rollout header edits."""

from __future__ import annotations

import json


def _skip_ws_bytes(buf: bytes, pos: int, end: int) -> int:
    while pos < end and buf[pos] in (0x20, 0x09, 0x0A, 0x0D):
        pos += 1
    return pos


def _scan_json_string_end(buf: bytes, pos: int, end: int) -> int:
    """Given pos at opening '\"', return byte index immediately after closing '\"'."""
    if pos >= end or buf[pos] != 0x22:
        raise ValueError("expected JSON string")
    pos += 1
    while pos < end:
        b = buf[pos]
        if b == 0x5C:  # '\\'
            pos += 2
            continue
        if b == 0x22:  # '"'
            return pos + 1
        pos += 1
    raise ValueError("unterminated JSON string")


def _scan_json_value_end(buf: bytes, pos: int, end: int) -> int:
    """Given pos at start of a JSON value, return byte index immediately after it."""
    if pos >= end:
        raise ValueError("unexpected end of JSON value")
    b = buf[pos]
    if b == 0x22:  # '"'
        return _scan_json_string_end(buf, pos, end)
    if b in (0x7B, 0x5B):  # '{' or '['
        depth = 1
        pos += 1
        while pos < end and depth > 0:
            cur = buf[pos]
            if cur == 0x22:
                pos = _scan_json_string_end(buf, pos, end)
                continue
            if cur in (0x7B, 0x5B):
                depth += 1
            elif cur in (0x7D, 0x5D):
                depth -= 1
            pos += 1
        if depth != 0:
            raise ValueError("unterminated JSON container")
        return pos
    while pos < end and buf[pos] not in (0x2C, 0x7D, 0x5D, 0x20, 0x09, 0x0A, 0x0D):
        pos += 1
    return pos


def _find_payload_member_spans(
    line: bytes,
) -> list[tuple[str, int, int, int | None, int | None]]:
    """Locate direct members of root['payload'] as (key, key_start, val_end, prev_comma, next_comma)."""
    end = len(line)
    pos = _skip_ws_bytes(line, 0, end)
    if pos >= end or line[pos] != 0x7B:  # '{'
        raise ValueError("root is not a JSON object")
    pos += 1
    pos = _skip_ws_bytes(line, pos, end)
    if pos < end and line[pos] == 0x7D:  # empty root
        return []

    payload_open: int | None = None
    while pos < end:
        if line[pos] != 0x22:
            raise ValueError("expected root object key")
        k_end = _scan_json_string_end(line, pos, end)
        key_str = json.loads(line[pos:k_end].decode("utf-8"))
        pos = _skip_ws_bytes(line, k_end, end)
        if pos >= end or line[pos] != 0x3A:  # ':'
            raise ValueError("expected ':' in root object")
        pos = _skip_ws_bytes(line, pos + 1, end)
        if key_str == "payload" and pos < end and line[pos] == 0x7B:
            payload_open = pos
            break
        pos = _scan_json_value_end(line, pos, end)
        pos = _skip_ws_bytes(line, pos, end)
        if pos < end and line[pos] == 0x2C:  # ','
            pos = _skip_ws_bytes(line, pos + 1, end)
            continue
        break

    if payload_open is None:
        return []

    members: list[tuple[str, int, int, int | None, int | None]] = []
    pos = _skip_ws_bytes(line, payload_open + 1, end)
    if pos < end and line[pos] == 0x7D:  # empty payload
        return []

    prev_comma: int | None = None
    while pos < end:
        if line[pos] != 0x22:
            raise ValueError("expected payload key")
        key_start = pos
        key_end = _scan_json_string_end(line, pos, end)
        key_str = json.loads(line[key_start:key_end].decode("utf-8"))
        pos = _skip_ws_bytes(line, key_end, end)
        if pos >= end or line[pos] != 0x3A:
            raise ValueError("expected ':' in payload object")
        val_start = _skip_ws_bytes(line, pos + 1, end)
        val_end = _scan_json_value_end(line, val_start, end)
        after_val = _skip_ws_bytes(line, val_end, end)
        if after_val < end and line[after_val] == 0x2C:
            next_comma: int | None = after_val
            members.append((key_str, key_start, val_end, prev_comma, next_comma))
            prev_comma = after_val
            pos = _skip_ws_bytes(line, after_val + 1, end)
            continue
        if after_val < end and line[after_val] == 0x7D:
            members.append((key_str, key_start, val_end, prev_comma, None))
            return members
        raise ValueError("expected ',' or '}' in payload object")

    raise ValueError("unterminated payload object")
