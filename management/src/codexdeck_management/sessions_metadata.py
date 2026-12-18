"""Byte-preserving rollout header edits."""

from __future__ import annotations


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
