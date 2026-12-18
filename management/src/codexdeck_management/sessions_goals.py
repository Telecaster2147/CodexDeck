"""Goal evidence, clear markers and synchronization."""

from __future__ import annotations

import os
import re
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from .sessions_store import open_sqlite_ro

GOAL_FIELDS = (
    "thread_id", "goal_id", "objective", "status", "token_budget", "tokens_used",
    "time_used_seconds", "created_at_ms", "updated_at_ms",
)


def read_goals(home: Path) -> dict[str, tuple[tuple, bool]]:
    db = home / "goals_1.sqlite"
    if not db.exists():
        return {}
    if db.is_symlink():
        raise ValueError(f"Goal 数据库必须是 Home 的本地文件：{db}")
    with closing(open_sqlite_ro(db)) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        if "thread_goals" not in tables:
            return {}
        deferred = set()
        if "thread_goal_continuation_deferrals" in tables:
            deferred = {row[0] for row in conn.execute("SELECT thread_id FROM thread_goal_continuation_deferrals")}
        return {row[0]: (tuple(row), row[0] in deferred)
                for row in conn.execute("SELECT " + ", ".join(GOAL_FIELDS) + " FROM thread_goals")}


def goal_revision(row: tuple) -> tuple[int, int]:
    # Lifecycle events can update an old Goal after a newer Goal was created in another Home.
    return row[-2], row[-1]


@dataclass(frozen=True)
class GoalClear:
    at_ms: int


def goal_clear_time(home: Path, tid: str) -> int:
    if not re.fullmatch(r"[0-9a-f-]{36}", tid):
        return -1
    path = home / "sessions" / ".codex-auto-goal-clears" / tid
    try:
        with path.open("rb") as stream:
            return max((int(line) for line in stream if line.strip().isdigit()), default=-1)
    except FileNotFoundError:
        return -1


def goal_lines(stream, path: Path, cache):
    # Cache only byte offsets, never prompts or Goal text. Re-read candidate events
    # against the current SQLite versions and clear markers on every invocation.
    if cache is None:
        yield from stream
        return
    info = os.fstat(stream.fileno())
    version = [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]
    previous, updated = cache
    entry = previous.get(str(path))
    if (isinstance(entry, list) and len(entry) == 2 and entry[0] == version
            and isinstance(entry[1], list)
            and all(type(n) is int and 0 <= n < info.st_size for n in entry[1])):
        updated[str(path)] = entry
        for offset in entry[1]:
            stream.seek(offset)
            yield stream.readline()
        return
    offsets = []
    offset = 0
    for line in stream:
        if b"thread_goal_updated" in line or b"thread_goal_cleared" in line:
            offsets.append(offset)
            yield line
        offset += len(line)
    updated[str(path)] = [version, offsets]
