"""Scoped spawn edge planning and index repair."""

from __future__ import annotations

import sqlite3
from collections import deque
from contextlib import ExitStack, closing
from pathlib import Path

from .sessions_catalog import session_files
from .sessions_guards import identity
from .sessions_rollouts import rollout_version
from .sessions_scope import check_local_databases, lock_thread_writer, related_homes
from .sessions_store import find_state_db, local_state_db, open_sqlite_ro


def _scoped_rows(conn, query, column, ids):
    if ids is None:
        yield from conn.execute(query)
        return
    keys = sorted(ids)
    for start in range(0, len(keys), 500):
        batch = keys[start:start + 500]
        placeholders = ",".join("?" for _ in batch)
        clause = "AND" if " WHERE " in query else "WHERE"
        yield from conn.execute(f"{query} {clause} {column} IN ({placeholders})", batch)


def spawn_index_rows(db: Path, ids=None) -> tuple[dict, dict]:
    with closing(open_sqlite_ro(db)) as conn:
        conn.execute("BEGIN")
        rows = {row["id"]: dict(row) for row in
                _scoped_rows(conn, "SELECT * FROM threads", "id", ids)}
        edges = {
            child: (parent, status) for child, parent, status in
            _scoped_rows(conn, "SELECT child_thread_id, parent_thread_id, status "
                         "FROM thread_spawn_edges", "child_thread_id", ids)
        }
    return rows, edges


# Portable rollout metadata. Target-local account, project, pin and section fields
# use the destination schema defaults when a row is missing.
SPAWN_THREAD_FIELDS = (
    "id", "rollout_path", "created_at", "updated_at", "source", "model_provider",
    "cwd", "title", "sandbox_policy", "approval_mode", "tokens_used",
    "has_user_event", "archived", "archived_at", "git_sha", "git_branch",
    "git_origin_url", "cli_version", "first_user_message", "agent_nickname",
    "agent_role", "model", "reasoning_effort", "agent_path", "created_at_ms",
    "updated_at_ms", "thread_source", "preview", "recency_at", "recency_at_ms",
    "history_mode", "name", "originator",
)


def plan_spawn_index(home: Path, root: str | None, *, catalog=None):
    files = session_files(home) if catalog is None else catalog
    edges = {}
    children: dict[str, set[str]] = {}
    for child, occurrences in files.items():
        for path, _ in occurrences:
            header = files.headers[path]
            if not header.valid_payload:
                raise ValueError(f"会话 rollout 头部无效：{child}")
            parent = header.spawn_parent
            if parent is not None:
                if not isinstance(parent, str):
                    raise ValueError(f"父会话 ID 格式无效：{child}")
                children.setdefault(parent, set()).add(child)

    pending = deque([root] if root else sorted(children))
    visited = set()
    while pending:
        parent = pending.popleft()
        if parent in visited:
            continue
        visited.add(parent)
        for child in sorted(children.get(parent, ())):
            if edges.setdefault(child, parent) != parent:
                raise ValueError(f"子代理存在多个父会话：{child}")
            pending.append(child)
    for child in edges:
        ancestors = {child}
        parent = edges[child]
        while parent in edges:
            if parent in ancestors:
                raise ValueError(f"子代理父子关系存在环：{child}")
            ancestors.add(parent)
            parent = edges[parent]
    nodes = set(edges) | set(edges.values())
    if root and not nodes:
        if root not in files or len(files[root]) != 1:
            raise ValueError(f"主会话 rollout 缺失或不唯一：{root}")
        return {}, edges
    for tid in nodes:
        if len(files.get(tid, ())) != 1:
            raise ValueError(f"会话树的 rollout 缺失或不唯一：{tid}")
    return {tid: files[tid][0] for tid in sorted(nodes)}, edges


def spawn_plan(home: Path, root: str | None, previous=None):
    if previous is None:
        catalog = session_files(home)
    else:
        old_catalog, old_files, old_edges = previous
        cache = {rollout_version(header.info): header for header in old_catalog.headers.values()}
        catalog = session_files(home, reuse=cache)
    files, edges = plan_spawn_index(home, root, catalog=catalog)
    if previous is not None:
        if files != old_files or edges != old_edges:
            raise RuntimeError("会话树范围已变化，请重新准备。")
        nodes = set(files) | ({root} if root else set())
        for tid in nodes:
            old_path = old_catalog[tid][0][0]
            path = catalog[tid][0][0]
            old, new = old_catalog.headers[old_path], catalog.headers[path]
            if (old_catalog.physical[old_path] != catalog.physical[path]
                    or rollout_version(old.info)[:2] != rollout_version(new.info)[:2]
                    or old.signature != new.signature or new.info.st_size < old.info.st_size
                    or (new.info.st_size == old.info.st_size
                        and rollout_version(old.info) != rollout_version(new.info))):
                raise RuntimeError(f"会话 rollout 已变化，请重新准备：{tid}")
    return catalog, files, edges


def repair_spawn_index(home: Path, root: str | None, *, execute: bool, plan=None) -> tuple[int, int]:
    check_local_databases(home)
    plan = spawn_plan(home, root) if plan is None else plan
    _, files, expected = plan
    if not expected:
        return 0, 0
    db = find_state_db(home)
    db_identity = identity(db, version=False)
    current_rows, current_edges = spawn_index_rows(db, files if root else None)
    missing = files.keys() - current_rows.keys()
    paths = {
        tid for tid, (path, archived) in files.items() if tid in current_rows
        and (Path(current_rows[tid]["rollout_path"]).resolve() != path.resolve()
             or current_rows[tid]["archived"] != int(archived))
    }
    absent_edges = expected.keys() - current_edges.keys()
    for child in expected.keys() & current_edges.keys():
        if current_edges[child][0] != expected[child]:
            raise ValueError(f"目标 Home 的父子关系与 rollout 冲突：{child}")
    if not (missing or paths or absent_edges) or not execute:
        return len(missing | paths), len(absent_edges)

    donor_rows = {}
    donor_edges = {}
    for peer in related_homes(home):
        if peer == home:
            continue
        check_local_databases(peer)
        peer_db = local_state_db(peer)
        if peer_db is None:
            continue
        rows, edges = spawn_index_rows(peer_db, missing | absent_edges if root else None)
        for tid in missing & rows.keys():
            path, _ = files[tid]
            if Path(rows[tid]["rollout_path"]).resolve() == path.resolve():
                donor_rows.setdefault(tid, rows[tid])
        for child in absent_edges & edges.keys():
            parent, status = edges[child]
            if parent == expected[child] and child in rows:
                path, _ = files[child]
                if Path(rows[child]["rollout_path"]).resolve() == path.resolve():
                    donor_edges.setdefault(child, (parent, status))
    if unresolved := (missing - donor_rows.keys()) | (absent_edges - donor_edges.keys()):
        raise ValueError(f"{home} 缺少可核对的原生索引记录：{', '.join(sorted(unresolved))}")

    with ExitStack() as locks:
        for tid in sorted(missing | paths | absent_edges):
            locks.enter_context(lock_thread_writer(home, tid))
        catalog, _, _ = spawn_plan(home, root, plan)
        if find_state_db(home) != db or identity(db, version=False) != db_identity:
            raise RuntimeError("目标会话索引已变化，请重新准备。")
        with closing(sqlite3.connect(db.as_uri() + "?mode=rw", uri=True, timeout=5)) as conn, conn:
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("BEGIN IMMEDIATE")
            for tid, (path, _) in files.items():
                if (path.resolve() != catalog.physical[path]
                        or rollout_version(path.lstat()) != rollout_version(catalog.headers[path].info)):
                    raise RuntimeError(f"会话 rollout 已变化，请重新准备：{tid}")
            columns = {row[1] for row in conn.execute("PRAGMA table_info(threads)")}
            for tid in sorted(missing):
                path, archived = files[tid]
                row = {**donor_rows[tid], "rollout_path": str(path), "archived": int(archived)}
                if not archived:
                    row["archived_at"] = None
                fields = [key for key in SPAWN_THREAD_FIELDS if key in columns and key in row]
                conn.execute(f"INSERT INTO threads ({', '.join(fields)}) "
                             f"VALUES ({', '.join('?' for _ in fields)}) ON CONFLICT(id) DO NOTHING",
                             [row[key] for key in fields])
            for tid in sorted(paths):
                path, archived = files[tid]
                old = current_rows[tid]
                conn.execute("UPDATE threads SET rollout_path=?, archived=?, "
                             "archived_at=CASE WHEN ? THEN archived_at ELSE NULL END "
                             "WHERE id=? AND rollout_path=? AND archived=?",
                             (str(path), int(archived), int(archived), tid,
                              old["rollout_path"], old["archived"]))
            for child, (parent, status) in sorted(donor_edges.items()):
                conn.execute("INSERT INTO thread_spawn_edges (parent_thread_id, child_thread_id, status) "
                             "VALUES (?, ?, ?) ON CONFLICT(child_thread_id) DO NOTHING",
                             (parent, child, status))
            for tid, (path, archived) in files.items():
                row = conn.execute("SELECT rollout_path, archived FROM threads WHERE id=?", (tid,)).fetchone()
                if row is None or Path(row[0]).resolve() != path.resolve() or row[1] != int(archived):
                    raise RuntimeError(f"校验目标会话索引失败：{tid}")
            for child, parent in expected.items():
                edge = conn.execute("SELECT parent_thread_id FROM thread_spawn_edges WHERE child_thread_id=?",
                                    (child,)).fetchone()
                if edge != (parent,):
                    raise RuntimeError(f"校验目标父子关系失败：{child}")
    return len(missing | paths), len(absent_edges)
