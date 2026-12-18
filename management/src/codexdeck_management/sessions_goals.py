"""Goal evidence, clear markers and synchronization."""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import time
import uuid
from contextlib import closing, nullcontext
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from codexdeck.xdg import cache_home, private_directory

from .sessions_catalog import home_map, session_files
from .sessions_rpc import AppServerClient
from .sessions_scope import (
    atomic_json,
    check_local_databases,
    lock_thread_writer,
    related_homes,
    require_idle_homes,
)
from .sessions_store import open_sqlite_ro, resolve_codex_bin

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


def sync_goals(home: Path, goals, binary: Path | None, *, execute: bool, activate: bool = False,
               lock_target_thread: bool = False, catalog=None) -> int:
    if not goals:
        return 0
    existing = read_goals(home)
    updates = []
    entries = session_files(home) if catalog is None else catalog
    for tid, files in entries.items():
        if len(files) != 1:
            continue
        path = files[0][0]
        goal = goals.get(path.resolve() if catalog is None else path)
        if goal is None:
            continue
        if isinstance(goal, GoalClear):
            current = existing.get(tid)
            if current is not None and current[0][-2] <= goal.at_ms:
                updates.append((tid, goal))
            continue
        row, deferred = goal
        if activate and row[3] == "usage_limited":
            row = (*row[:3], "active", *row[4:-1], max(row[-1] + 1, time.time_ns() // 1_000_000))
        if existing.get(tid) != (row, deferred):
            updates.append((row, deferred))
    if not execute or not updates:
        return len(updates)
    check_local_databases(home)
    db = home / "goals_1.sqlite"
    if not existing and (not lock_target_thread or not db.is_file()):
        if lock_target_thread:
            require_idle_homes([home])
        if binary is None:
            raise FileNotFoundError("找不到用于初始化 Goal 数据库的原生 Codex")
        with AppServerClient(binary, home, timeout=30):
            pass
    with closing(sqlite3.connect(db.as_uri() + "?mode=rw", uri=True, timeout=5)) as conn, conn:
        fields = ", ".join(GOAL_FIELDS)
        values = ", ".join("?" for _ in GOAL_FIELDS)
        columns = ", ".join(f"{field}=excluded.{field}" for field in GOAL_FIELDS[1:])
        for row, deferred in updates:
            tid = row if isinstance(deferred, GoalClear) else row[0]
            guard = lock_thread_writer(home, tid) if lock_target_thread else nullcontext()
            with guard:
                if isinstance(deferred, GoalClear):
                    deleted = conn.execute(
                        "DELETE FROM thread_goals WHERE thread_id=? AND created_at_ms<=?",
                        (tid, deferred.at_ms),
                    )
                    if deleted.rowcount:
                        conn.execute("DELETE FROM thread_goal_continuation_deferrals WHERE thread_id=?", (tid,))
                    if lock_target_thread:
                        conn.commit()
                    continue
                conn.execute(f"INSERT INTO thread_goals ({fields}) VALUES ({values}) "
                             f"ON CONFLICT(thread_id) DO UPDATE SET {columns} "
                             "WHERE (excluded.created_at_ms, excluded.updated_at_ms) >= "
                             "(thread_goals.created_at_ms, thread_goals.updated_at_ms)", row)
                saved = conn.execute("SELECT goal_id, updated_at_ms FROM thread_goals WHERE thread_id=?", (row[0],)).fetchone()
                if saved != (row[1], row[-1]):
                    continue
                if deferred:
                    conn.execute("INSERT OR IGNORE INTO thread_goal_continuation_deferrals VALUES (?)", (row[0],))
                else:
                    conn.execute("DELETE FROM thread_goal_continuation_deferrals WHERE thread_id=?", (row[0],))
                if lock_target_thread:
                    conn.commit()
    return len(updates)


def cmd_sync_goal(args: argparse.Namespace) -> int:
    target = args.codex_home
    homes = related_homes(target)
    for home in homes:
        check_local_databases(home)
    if args.clear_shared:
        thread_id = str(uuid.UUID(args.thread_id))
        files = session_files(target).get(thread_id, [])
        stamp = goal_clear_time(target, thread_id)
        if len(files) != 1 or stamp < 0:
            raise ValueError(f"找不到已确认的 Goal 清除记录：{thread_id}")
        clears = {files[0][0].resolve(): GoalClear(stamp)}
        count, failed = 0, False
        for home in homes:
            try:
                count += sync_goals(home, clears, None, execute=True, lock_target_thread=True)
            except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
                failed = True
                print(f"Goal 清除待同步：{home} · {exc}", file=sys.stderr)
        if count:
            print(f"已清除旧 Goal：{count} 条")
        return 2 if failed else 0
    goals = collect_goals(homes, args.thread_id)
    count = sync_goals(target, goals, resolve_codex_bin(args.codex_bin, target),
                       execute=True, activate=args.resume_after_limit, lock_target_thread=True)
    if count:
        print(f"已同步 Goal：{count} 条")
    return 0


def sync_goal_catalog(homes, catalog, *, catalogs=None, persist=True):
    path = cache_home() / "codex-sessions" / "goal-offsets-v1.json"
    try:
        previous = json.loads(path.read_bytes())
    except (OSError, ValueError):
        previous = {}
    updated = {}
    goals = collect_goals(homes, catalog=catalog, catalogs=catalogs, cache=(previous if isinstance(previous, dict) else {}, updated))
    if persist and updated != previous:
        try:
            private_directory(path.parent)
            atomic_json(path, updated)
        except OSError:
            print("Goal 索引缓存未保存，下次将重新扫描正文。", file=sys.stderr)
    return goals
