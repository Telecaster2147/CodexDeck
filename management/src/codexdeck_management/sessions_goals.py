"""Goal evidence, clear markers and synchronization."""

from __future__ import annotations

import json
import os
import re
import uuid
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .sessions_catalog import home_map, session_files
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


def rollout_goal(path: Path, tid: str, existing: tuple[tuple, bool] | None, *, cleared_at: int = -1,
                 cache=None):
    """Recover a newer persisted Goal event if the original Home database is absent."""
    snapshot = existing if existing and existing[0][-2] > cleared_at else None
    from_rollout = False
    with path.open("rb") as stream:
        for line in goal_lines(stream, path, cache):
            if b"thread_goal_updated" not in line and b"thread_goal_cleared" not in line:
                continue
            try:
                event = json.loads(line)
                payload = event["payload"]
                if event["type"] != "event_msg" or payload.get("threadId") != tid:
                    continue
                kind = payload.get("type")
                if kind == "thread_goal_cleared":
                    timestamp = datetime.fromisoformat(event["timestamp"].replace("Z", "+00:00"))
                    stamp = int(timestamp.timestamp() * 1000)
                    if timestamp.tzinfo:
                        cleared_at = max(cleared_at, stamp)
                        if snapshot is not None and snapshot[0][-2] <= cleared_at:
                            snapshot, from_rollout = None, False
                    continue
                if kind != "thread_goal_updated":
                    continue
                goal = payload["goal"]
                if not isinstance(goal, dict) or goal.get("threadId") != tid:
                    continue
                objective, status = goal["objective"], goal["status"]
                created, updated = goal["createdAt"], goal["updatedAt"]
                budget, tokens, seconds = goal.get("tokenBudget"), goal["tokensUsed"], goal["timeUsedSeconds"]
                if not isinstance(objective, str) or status not in {
                    "active", "paused", "blocked", "usage_limited", "budget_limited", "complete"
                } or any(type(value) is not int or value < 0 for value in (created, updated, tokens, seconds)):
                    continue
                if budget is not None and (type(budget) is not int or budget < 0):
                    continue
                stamp = updated * 1000
                revision = (created, stamp)
                baseline = (snapshot[0][-2] // 1000, snapshot[0][-1]) if snapshot else (-1, -1)
                if updated < created or (created * 1000 <= cleared_at and (
                    snapshot is None or snapshot[0][-2] // 1000 != created
                )):
                    continue
                if revision < baseline or (revision == baseline and not from_rollout):
                    continue
                same_goal = snapshot is not None and snapshot[0][-2] // 1000 == created
                goal_id = snapshot[0][1] if same_goal else str(uuid.uuid5(uuid.NAMESPACE_URL, f"codex-goal/{tid}/{created}"))
                created_ms = snapshot[0][-2] if same_goal else created * 1000
                deferred = snapshot[1] if same_goal else False
                snapshot = (tid, goal_id, objective, status, budget, tokens, seconds, created_ms, stamp), deferred
                from_rollout = True
            except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
                continue
    return snapshot if snapshot is not None or cleared_at < 0 else GoalClear(cleared_at)


def collect_goals(homes: list[Path], thread_id: str | None = None, *, catalog=None, cache=None, catalogs=None):
    goals: dict[Path, tuple[tuple, bool]] = {}
    files_by_path = {}
    clears: dict[Path, int] = {}
    scanned = set()
    for home, rows in home_map(homes, read_goals).items():
        entries = catalogs[home] if catalogs is not None else (
            session_files(home) if catalog is None else catalog
        )
        # A reused catalog has the same active root, hence the same clear markers.
        shared = catalog is not None or catalogs is not None
        repeat = shared and id(entries) in scanned
        if shared:
            scanned.add(id(entries))
        for tid in rows if repeat else entries:
            files = entries.get(tid, ())
            if (thread_id is not None and tid != thread_id) or len(files) != 1:
                continue
            key = files[0][0].resolve() if catalog is None and catalogs is None else files[0][0]
            files_by_path[key] = tid
            if not repeat:
                clears[key] = max(clears.get(key, -1), goal_clear_time(home, tid))
            if tid not in rows:
                continue
            row, deferred = rows[tid]
            previous = goals.get(key)
            if previous is None or goal_revision(row) > goal_revision(previous[0]):
                goals[key] = row, deferred
            elif goal_revision(row) == goal_revision(previous[0]):
                if row != previous[0]:
                    raise ValueError(f"Goal 存在同时间的冲突记录：{tid}")
                goals[key] = row, deferred or previous[1]
    return {path: goal for path, tid in files_by_path.items()
            if (goal := rollout_goal(path, tid, goals.get(path), cleared_at=clears[path], cache=cache)) is not None}
