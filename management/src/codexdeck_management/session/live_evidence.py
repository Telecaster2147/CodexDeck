"""Read and validate peer thread evidence before an online update."""

from __future__ import annotations

import hashlib
import json
import os
import stat
from contextlib import closing
from pathlib import Path

from .rollouts import read_rollout_header
from .scope import check_local_databases
from .spawn import _scoped_rows
from .store import local_state_db, open_sqlite_ro

_UPDATE_FIELDS = (
    "updated_at", "updated_at_ms", "recency_at", "recency_at_ms",
    "title", "preview", "first_user_message", "has_user_event", "tokens_used",
)


def _stamp(row, key="updated_at"):
    return row.get(key + "_ms") or (row.get(key) or 0) * 1000


def _source(value):
    if isinstance(value, str) and value.startswith("{"):
        return json.loads(value)
    return value


def _matches(row, path, archived, source):
    return (bool(row.get("rollout_path"))
            and (row["rollout_path"] == str(path) or Path(row["rollout_path"]).resolve() == path)
            and row.get("archived") == int(archived)
            and _source(row.get("source")) == source)


def _snapshot(home, ids):
    check_local_databases(home)
    db = local_state_db(home)
    if db is None:
        return {}, {}
    with closing(open_sqlite_ro(db)) as conn:
        conn.execute("BEGIN")
        rows = {row["id"]: dict(row) for row in _scoped_rows(
            conn, "SELECT * FROM threads", "id", ids)}
        edge_columns = {col[1] for col in conn.execute("PRAGMA table_info(thread_spawn_edges)")}
        edges = {}
        if {"parent_thread_id", "child_thread_id", "status"} <= edge_columns:
            edges = {child: (parent, status) for child, parent, status in _scoped_rows(
                conn, "SELECT child_thread_id,parent_thread_id,status FROM thread_spawn_edges",
                "child_thread_id", ids)}
    return rows, edges


def _header(path, roots, archived, tid):
    if path.resolve() != path or not path.is_relative_to(roots[int(archived)]):
        raise ValueError("rollout outside shared library")
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("invalid rollout")
    header = read_rollout_header(path)
    with path.open("rb") as stream:
        first = stream.readline()
        obj = json.loads(first)
        payload = obj.get("payload") if isinstance(obj, dict) else None
        actual = os.fstat(stream.fileno())
    if (not isinstance(payload, dict) or not os.path.samestat(info, header.info) or not os.path.samestat(info, actual)
            or hashlib.sha256(first).digest() != header.signature
            or not header.session_meta or header.thread_id != tid or payload.get("id") != tid
            or not payload.get("source")):
        raise ValueError("invalid session metadata")
    return header, payload


def _location(row, path, archived, roots):
    raw = row.get("rollout_path")
    if raw == str(path):
        return True
    if not raw or not Path(raw).is_absolute():
        return False
    old = Path(raw).resolve()
    if old == path:
        return True
    # An absent old pointer is repairable only across the two shared roots,
    # with an identical filename and the old archive state.
    return (not Path(raw).exists() and old.name == path.name
            and old.is_relative_to(roots[not archived])
            and row.get("archived") == int(not archived))


def _updates(current, candidate, path, archived, columns):
    values = {"rollout_path": str(path), "archived": int(archived)}
    if "archived_at" in columns and (not archived or not current.get("archived_at")
                                     or current.get("archived") != int(archived)):
        values["archived_at"] = candidate.get("archived_at") if archived else None
    if _stamp(candidate) > _stamp(current):
        for key in _UPDATE_FIELDS:
            if key in candidate and key in columns and key not in ("recency_at", "recency_at_ms"):
                values[key] = candidate[key]
    if _stamp(candidate, "recency_at") > _stamp(current, "recency_at"):
        values.update((key, candidate[key]) for key in ("recency_at", "recency_at_ms")
                      if key in candidate and key in columns)
    return {key: value for key, value in values.items() if current.get(key) != value}
