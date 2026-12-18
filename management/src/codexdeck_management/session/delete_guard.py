"""Verify deletion against original index pointers and physical rollout files."""

from __future__ import annotations

from contextlib import closing
from pathlib import Path


def raw_pointers(home, ids):
    from .. import sessions

    state = sessions.local_state_db(home)
    if state is None:
        return {}
    ids = sorted(ids)
    with closing(sessions.open_sqlite_ro(state)) as conn:
        return {
            tid: path
            for start in range(0, len(ids), 400)
            for batch in [ids[start:start + 400]]
            for tid, path in conn.execute(
                f"SELECT id,rollout_path FROM threads WHERE id IN ({','.join('?' for _ in batch)})", batch
            )
        }


def physical_path(raw):
    if isinstance(raw, str) and (path := Path(raw)).is_absolute():
        return path.resolve()
    return None


def verified_paths(homes, catalogs, targets):
    """A display path can be inferred, but a destructive write requires agreement."""
    from .. import sessions

    ids = {row.id for row in targets}
    raw = {}
    roots = {}
    for home in homes:
        sessions.check_local_databases(home)
        raw[home] = raw_pointers(home, ids)
        roots[home] = sessions.session_roots(home)
    known_roots = set().union(*roots.values())
    paths, skipped = {}, {}
    for row in targets:
        tid = row.id
        found = {path.resolve() for index in catalogs.values() for path, _ in index.get(tid, [])}
        expected = physical_path(row.rollout_path)
        if len(found) > 1:
            skipped[tid] = "同一 ID 对应多个会话文件"
        elif expected is None or not any(expected.is_relative_to(root) for root in known_roots):
            skipped[tid] = "原始索引路径无法核实，请先对齐"
        elif found != ({expected} if row.rollout_exists else set()):
            skipped[tid] = "会话文件范围已变化，请重新预览"
        elif not row.rollout_exists and (expected.exists() or expected.is_symlink()):
            skipped[tid] = "原始索引路径仍存在，请先核对"
        elif any(tid in index and (
            physical_path(index[tid]) != expected
            or not any(expected.is_relative_to(root) for root in roots[home])
        ) for home, index in raw.items()):
            skipped[tid] = "原始索引指向其他路径，请先核对"
        elif row.rollout_exists and expected.stat().st_nlink != 1:
            skipped[tid] = "会话正文有其他硬链接，请先核对"
        else:
            paths[tid] = expected
    return paths, skipped, raw


def check_approval(args, home, targets):
    approved = getattr(args, "approved_targets", None)
    if args.execute and approved is not None and approved.get(str(home)) != sorted(row.id for row in targets):
        raise RuntimeError("会话清理范围已变化，请重新预览。")
