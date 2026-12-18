"""Scoped spawn edge planning and index repair."""

from __future__ import annotations

from collections import deque
from contextlib import closing
from pathlib import Path

from .sessions_catalog import session_files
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
