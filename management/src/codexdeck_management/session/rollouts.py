"""Transient evidence derived from rollout headers."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


@dataclass(frozen=True, slots=True)
class RolloutHeader:
    info: os.stat_result
    signature: bytes
    thread_id: str | None
    session_meta: bool
    valid_payload: bool
    fork: str | None
    spawn_parent: str | bool | None
    guardian_parent: str | None
    parents: tuple[str, ...]
    empty_timestamp: float | None


def rollout_version(info: os.stat_result):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _empty_timestamp(row, payload, references):
    if (any(references) or payload.get("thread_source") != "user"
            or payload.get("source") not in ("cli", "vscode")
            or any(payload.get(key) for key in (
                "name", "title", "agent_nickname", "first_user_message", "is_pinned", "goal",
                "messages", "has_user_event", "tokens_used", "preview",
            ))):
        return None
    stamp = payload.get("timestamp") or row.get("timestamp")
    try:
        moment = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        return moment.timestamp() if moment.tzinfo else 0
    except (AttributeError, ValueError, OSError, OverflowError):
        return 0


def read_rollout_header(path: Path) -> RolloutHeader:
    with path.open("rb") as stream:
        info = os.fstat(stream.fileno())
        first = stream.readline()
        after = os.fstat(stream.fileno())
    try:
        row = json.loads(first)
    except ValueError:
        row = None
    row = row if isinstance(row, dict) else {}
    valid_payload = isinstance(row.get("payload"), dict)
    payload = row["payload"] if valid_payload else {}
    session_meta = valid_payload and row.get("type") == "session_meta"
    tid = payload.get("id")
    source = payload.get("source")
    agent = source.get("subagent") if isinstance(source, dict) else None
    spawn = agent.get("thread_spawn") if isinstance(agent, dict) else None
    spawn_parent = spawn.get("parent_thread_id") if isinstance(spawn, dict) else None
    parent = payload.get("parent_thread_id")
    fork = payload.get("forked_from_id")
    refs = (fork, parent, payload.get("attached_thread_parent_id"), spawn_parent)
    complete = after.st_size == len(first) and rollout_version(info) == rollout_version(after)
    return RolloutHeader(
        info, hashlib.sha256(first).digest(), tid if isinstance(tid, str) else None,
        session_meta, valid_payload, fork if isinstance(fork, str) and fork else None,
        spawn_parent if isinstance(spawn_parent, str) or spawn_parent is None else True,
        parent if isinstance(parent, str) and source == {"subagent": {"other": "guardian"}} else None,
        tuple(ref for ref in refs[1:] if isinstance(ref, str) and ref),
        _empty_timestamp(row, payload, refs) if session_meta and complete else None,
    )
