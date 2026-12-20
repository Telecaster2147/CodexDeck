"""Journal durable removal and metadata cleanup for shared session deletion."""

from __future__ import annotations

import json
import os
from pathlib import Path
from uuid import UUID

from . import delete_turn_metadata
from .delete_evidence import compatible, snapshot
from .guards import digest, identity

JOURNAL = ".codex-sessions-delete.json"


def pending_homes(homes):
    return [home for home in homes if (home / JOURNAL).exists() or (home / JOURNAL).is_symlink()]


def require_no_pending(homes):
    if pending := pending_homes(homes):
        names = "、".join(map(str, pending))
        raise RuntimeError(f"发现待处理的会话删除记录：{names}。请先运行 codex-s recover-deletions。")


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _scope(homes):
    from .. import sessions

    return {
        str(home): [list(identity(home / name, version=False)) for name in sessions.SHARED_SESSION_DIRS]
        for home in homes
    }


def prepare(home, homes, paths, affected):
    from .. import sessions

    journal = home / JOURNAL
    require_no_pending(homes)
    with_body = {tid for tid, path in paths.items() if path.is_file()}
    data = {
        "version": 2, "scope": _scope(homes),
        "paths": {tid: str(path) for tid, path in paths.items()},
        "metadata": {str(item): snapshot(item, ids) for item, ids in affected.items()},
        "turn_metadata": {
            str(item): delete_turn_metadata.snapshot(item, with_body.intersection(ids))
            for item, ids in affected.items()
        },
    }
    sessions.atomic_json(journal, data)
    sync_directory(home)
    return data


def plan(journal, homes, data):
    from .. import sessions

    disposition, tasks = {}, {}
    if isinstance(data, list) or isinstance(data, dict) and data.get("version") == 1:
        disposition["journal"] = "旧记录缺少原始索引身份，可归档记录并保留数据"
        return disposition, tasks
    if (not isinstance(data, dict) or data.get("version") != 2
            or not isinstance(data.get("paths"), dict) or not isinstance(data.get("metadata"), dict)):
        raise ValueError(f"删除收尾记录无效：{journal}")
    if data.get("scope") != _scope(homes):
        raise ValueError(f"删除收尾的 Home 范围已变化：{journal}")
    items = {str(home): home for home in homes}
    if data["metadata"].keys() - items.keys():
        raise ValueError(f"删除收尾记录包含范围外的 Home：{journal}")
    caches = data.get("turn_metadata", {})
    if not isinstance(caches, dict) or caches.keys() - data["metadata"].keys():
        raise ValueError(f"删除收尾记录包含无效缓存范围：{journal}")
    known_roots = set().union(*(sessions.session_roots(home) for home in homes))
    for tid, raw in data["paths"].items():
        if str(UUID(tid)) != tid or not isinstance(raw, str) or not any(
            Path(raw).resolve().is_relative_to(root) for root in known_roots
        ):
            raise ValueError(f"删除收尾记录包含无效会话路径：{journal}")
    catalogs = sessions.session_catalogs(homes)
    existing = set().union(*catalogs.values())
    for tid, path in data["paths"].items():
        body = Path(path)
        if tid in existing or body.exists() or body.is_symlink():
            disposition[tid] = "正文仍存在或已重建，保留"
    for name, expected in data["metadata"].items():
        if not isinstance(expected, dict) or expected.keys() - data["paths"].keys():
            raise ValueError(f"删除收尾记录包含无效索引：{journal}")
        home = items[name]
        sessions.check_local_databases(home)
        local = snapshot(home, expected.keys() - disposition.keys())
        for tid, observed in local.items():
            if not compatible(expected[tid], observed):
                disposition[tid] = "索引、历史或数据库身份已变化，保留"
        cache = caches.get(name, {})
        if not isinstance(cache, dict) or not isinstance(cache.get("rows", {}), dict) or (
            cache.get("rows", {}).keys() - expected.keys()
        ):
            raise ValueError(f"删除收尾记录包含无效缓存证据：{journal}")
        for tid in delete_turn_metadata.changed(home, cache, local.keys() - disposition.keys()):
            disposition[tid] = "回合元数据缓存已变化，保留"
        tasks[home] = set(local)
    return disposition, {home: sorted(ids - disposition.keys()) for home, ids in tasks.items()}


def finish(journal, data, skipped, tasks):
    from .. import sessions

    for home, ids in tasks.items():
        if ids:
            delete_turn_metadata.finish(home, data.get("turn_metadata", {}).get(str(home), {}), ids)
            sessions.cleanup_sqlite_fallback(home, sessions.local_state_db(home), ids)
    if skipped:
        kept = journal.with_name(f".codex-sessions-delete-retained-{digest(data)[:16]}.json")
        if kept.exists() or kept.is_symlink():
            if kept.is_symlink() or json.loads(kept.read_bytes()) != data:
                raise RuntimeError(f"无法保存待核对的删除记录：{kept}")
        else:
            os.link(journal, kept)
            sync_directory(journal.parent)
    journal.unlink()
    sync_directory(journal.parent)


def finish_new(home, homes, data):
    journal = home / JOURNAL
    skipped, tasks = plan(journal, homes, data)
    if skipped:
        raise RuntimeError("会话删除收尾尚未完成，请运行 codex-s recover-deletions。")
    finish(journal, data, skipped, tasks)
