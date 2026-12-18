"""Read the latest user task incrementally from an active rollout."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, replace
from pathlib import Path

from codexdeck.codex.mutable_stream import STREAM_ANCHOR_BYTES, anchor_matches
from codexdeck.config import MAX_SESSION_TAIL
from codexdeck.utils import message_text


def _latest_task_in_records(payload: bytes) -> str:
    for line in reversed(payload.decode("utf-8", errors="replace").splitlines()):
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(record, dict) or record.get("type") != "response_item":
            continue
        item = record.get("payload")
        if (
            not isinstance(item, dict)
            or item.get("type") != "message"
            or item.get("role") != "user"
        ):
            continue
        text = message_text(item).strip()
        if text and not text.startswith(("<environment_context>", "<turn_aborted>", "# AGENTS.md")):
            return " ".join(text.split())
    return ""


@dataclass
class TaskCursor:
    signature: tuple[int, int, int, int, int]
    offset: int = 0
    anchor: bytes = b""
    partial: bytes = b""
    skipping: bool = False
    task: str = ""


class LatestTaskReader:
    """Track recent user input independently of the event parser's backlog."""

    def __init__(self) -> None:
        self.cursors: dict[str, TaskCursor] = {}

    @staticmethod
    def _signature(stat: os.stat_result) -> tuple[int, int, int, int, int]:
        return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns

    def read(self, path: Path) -> str:
        key = str(path)
        cached = self.cursors.get(key)
        try:
            signature = self._signature(path.stat())
            if cached and cached.signature == signature and cached.offset == signature[2]:
                return cached.task
            with path.open("rb") as handle:
                signature = self._signature(os.fstat(handle.fileno()))
                size = signature[2]
                if (
                    cached and cached.signature[:2] == signature[:2]
                    and cached.offset <= size
                    and (cached.signature[2] != size or cached.signature == signature)
                    and anchor_matches(handle, cached)
                ):
                    cursor = replace(cached, signature=signature)
                else:
                    cursor = TaskCursor(signature)
                start = max(cursor.offset, size - MAX_SESSION_TAIL)
                if start > cursor.offset:
                    handle.seek(start - 1)
                    cursor.skipping = handle.read(1) != b"\n"
                    cursor.partial = b""
                handle.seek(start)
                fresh = handle.read(size - start)
                cursor.offset = start + len(fresh)
                if len(fresh) < STREAM_ANCHOR_BYTES and start:
                    handle.seek(max(0, cursor.offset - STREAM_ANCHOR_BYTES))
                    cursor.anchor = handle.read(min(cursor.offset, STREAM_ANCHOR_BYTES))
                else:
                    cursor.anchor = fresh[-STREAM_ANCHOR_BYTES:]
        except OSError:
            return ""
        if cursor.skipping:
            _, newline, fresh = fresh.partition(b"\n")
            cursor.skipping = not newline
        complete, newline, partial = (cursor.partial + fresh).rpartition(b"\n")
        if newline:
            cursor.task = _latest_task_in_records(complete) or cursor.task
        cursor.skipping = cursor.skipping or len(partial) > MAX_SESSION_TAIL
        cursor.partial = b"" if cursor.skipping else partial
        self.cursors[key] = cursor
        return cursor.task

    def prune(self, active_paths: set[str]) -> None:
        self.cursors = {key: value for key, value in self.cursors.items() if key in active_paths}
