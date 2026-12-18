"""Byte-preserving rollout header edits."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any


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


def build_patched_session_meta_line(
    raw_line: bytes,
    keys_to_remove: tuple[str, ...] = ("creator_account_id", "creator_user_id"),
) -> tuple[bytes | None, dict[str, Any]]:
    """Remove account-binding keys from session_meta.payload while preserving exact byte length.

    Returns (patched_line_bytes, removed_info) or (None, {}) if no change is needed.
    """
    if not raw_line:
        return None, {}
    obj = json.loads(raw_line.decode("utf-8"))
    if not isinstance(obj, dict) or obj.get("type") != "session_meta":
        return None, {}
    payload = obj.get("payload")
    if not isinstance(payload, dict):
        return None, {}

    target_set = set(keys_to_remove)
    present_keys = [k for k in keys_to_remove if k in payload]
    if not present_keys:
        return None, {}

    removed_info = {
        "removed_keys": present_keys,
        "creator_account_id": payload.get("creator_account_id"),
        "creator_user_id": payload.get("creator_user_id"),
    }

    expected_obj = copy.deepcopy(obj)
    for k in present_keys:
        expected_obj["payload"].pop(k, None)

    patched: bytes | None = None
    try:
        members = _find_payload_member_spans(raw_line)
        remove_indices = [i for i, m in enumerate(members) if m[0] in target_set]
        keep_indices = [i for i, m in enumerate(members) if m[0] not in target_set]
        if len(remove_indices) == len(present_keys) and keep_indices:
            first_kept = keep_indices[0]
            buf = bytearray(raw_line)
            for idx in remove_indices:
                _key, key_start, val_end, prev_comma, next_comma = members[idx]
                if idx < first_kept:
                    assert next_comma is not None
                    span_start, span_end = key_start, next_comma + 1
                else:
                    assert prev_comma is not None
                    span_start, span_end = prev_comma, val_end
                buf[span_start:span_end] = b" " * (span_end - span_start)
            patched = bytes(buf)
    except Exception:
        patched = None

    if patched is None:
        if raw_line.endswith(b"\r\n"):
            eol = b"\r\n"
        elif raw_line.endswith(b"\n"):
            eol = b"\n"
        else:
            eol = b""
        orig_body_len = len(raw_line) - len(eol)
        compact = json.dumps(
            expected_obj, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        pad = orig_body_len - len(compact)
        if pad < 0 or not compact.endswith(b"}"):
            raise ValueError(
                f"无法在不改变行长度的前提下修改 session_meta（原长={orig_body_len}, 新长={len(compact)}）"
            )
        patched = compact[:-1] + (b" " * pad) + b"}" + eol

    if len(patched) != len(raw_line):
        raise ValueError(
            f"行长度校验失败（原={len(raw_line)}, 新={len(patched)}）"
        )
    parsed_new = json.loads(patched.decode("utf-8"))
    if parsed_new != expected_obj:
        raise ValueError("改写后的 JSON 语义校验与预期不一致")
    new_payload = parsed_new.get("payload", {})
    for k in target_set:
        if k in new_payload:
            raise ValueError(f"未能移除字段 {k}")

    return patched, removed_info


def patch_rollout_line1_inplace(rollout_path: Path) -> dict[str, Any]:
    """Patch line 1 (session_meta) of a rollout JSONL file in-place with zero byte-offset shift."""
    orig_size = rollout_path.stat().st_size
    with rollout_path.open("rb") as fh:
        line1 = fh.readline()
        line2 = fh.readline()

    patched_line1, info = build_patched_session_meta_line(line1)
    if patched_line1 is None:
        return {"changed": False}

    with rollout_path.open("r+b") as fh:
        fh.seek(0)
        fh.write(patched_line1)
        fh.flush()
        os.fsync(fh.fileno())

    new_size = rollout_path.stat().st_size
    if new_size != orig_size:
        raise RuntimeError(
            f"原地写回后文件大小变化（{orig_size} -> {new_size}）：{rollout_path}"
        )
    with rollout_path.open("rb") as fh:
        check1 = fh.readline()
        check2 = fh.readline()
    if len(check1) != len(line1) or check2 != line2:
        raise RuntimeError(f"原地写回后第 1/2 行偏移发生变化：{rollout_path}")
    json.loads(check1.decode("utf-8"))
    if check2.strip():
        json.loads(check2.decode("utf-8"))
    return {"changed": True, **info}
