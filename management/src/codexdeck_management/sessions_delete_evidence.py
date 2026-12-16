"""Metadata signatures for safe retry after an interrupted session deletion."""

from __future__ import annotations

import json
from collections import defaultdict
from contextlib import closing

from .sessions_guards import digest, identity

STATE = {
    "threads": ("id",),
    "thread_spawn_edges": ("child_thread_id", "parent_thread_id"),
    "thread_read_receipts": ("thread_id",),
    "session_model_ids": ("session_id",),
}
HISTORY = dict.fromkeys(
    ("thread_items", "thread_turns", "thread_history_projection_state", "thread_realtime_items"),
    ("thread_id",),
)
GOALS = dict.fromkeys(("thread_goal_continuation_deferrals", "thread_goals"), ("thread_id",))


def _snapshot_db(path, tables, ids, result):
    from . import sessions

    version = list(identity(path, version=False))
    with closing(sessions.open_sqlite_ro(path)) as conn:
        sql = "SELECT name, sql FROM sqlite_schema WHERE type='table'"
        schemas = dict(conn.execute(sql))
        for table, columns in tables.items():
            if table not in schemas:
                continue
            marks = " OR ".join(f"{column} = ?" for column in columns)
            for tid in ids:
                rows = conn.execute(f"SELECT * FROM {table} WHERE {marks}", (tid,) * len(columns))
                sig = digest(sorted(digest(tuple(row)) for row in rows))
                result[tid][f"{path.name}:{table}"] = [version, schemas[table], sig]


def snapshot(home, ids):
    """Record only signatures of exact-ID rows, including metadata with no threads row."""
    from . import sessions

    result = {tid: {} for tid in ids}
    if state := sessions.local_state_db(home):
        _snapshot_db(state, STATE, ids, result)
    for history in sessions.find_history_dbs(home):
        _snapshot_db(history, HISTORY, ids, result)
    goals = home / "goals_1.sqlite"
    if goals.is_file():
        _snapshot_db(goals, GOALS, ids, result)
    index = home / "session_index.jsonl"
    lines = defaultdict(list)
    if index.is_file():
        with index.open("rb") as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict) and isinstance(tid := row.get("id"), str) and tid in result:
                    lines[tid].append(digest(line))
    marker_root = home / "sessions/.codex-auto-goal-clears"
    for tid in ids:
        result[tid]["index"] = [None, None, digest(lines[tid])]
        if marker_root.is_dir() and not marker_root.is_symlink():
            marker = marker_root / tid
            if "/" not in tid and tid not in (".", "..") and (marker.exists() or marker.is_symlink()):
                info = marker.lstat()
                result[tid]["marker"] = [None, None, digest((info.st_dev, info.st_ino, info.st_ctime_ns))]
    return result


def compatible(before, current):
    """A committed cleanup batch may have emptied a table. Changed or new rows block recovery."""
    if before.keys() - current.keys() - {"marker"} or current.keys() - before.keys():
        return False
    empty = digest([])
    return all(current[key][:2] == expected[:2] and current[key][2] in (expected[2], empty)
               for key, expected in before.items() if key in current)
