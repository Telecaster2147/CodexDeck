"""Scoped spawn edge planning and index repair."""

from __future__ import annotations

from collections import deque
from contextlib import closing
from pathlib import Path

from .sessions_catalog import session_files
from .sessions_rollouts import rollout_version
from .sessions_store import open_sqlite_ro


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
