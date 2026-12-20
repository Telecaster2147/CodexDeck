"""Inventory and compare disposable projections without loading whole images into RAM."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from codexdeck_management.session.history import compatible_history_layout

MIB = 1024 * 1024


@dataclass(frozen=True)
class Projection:
    home: Path
    db: Path
    tid: str
    size: int
    images: int
    position: tuple[int, int]


def is_primary_home(home):
    primary = Path.home() / ".codex"
    try:
        return home.samefile(primary)
    except FileNotFoundError:
        return False


def json_object(raw, error):
    try:
        value = json.loads(raw)
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError(error) from exc
    if not isinstance(value, dict):
        raise ValueError(error)
    return value


def inventory(api, homes, thread=None):
    rows = []
    totals = []
    for home in homes:
        api.check_local_databases(home)
        databases = api.find_history_dbs(home)
        for path in databases:
            with closing(api.open_sqlite_ro(path)) as db:
                db.execute("PRAGMA temp_store=MEMORY")
                db.execute("BEGIN")
                layout = api.history_layout(db)
                if not all(layout.values()):
                    raise ValueError(f"{home.name} 分页历史结构不兼容")
                pages = db.execute("PRAGMA page_size").fetchone()[0]
                free = db.execute("PRAGMA freelist_count").fetchone()[0] * pages
                total = db.execute("PRAGMA page_count").fetchone()[0] * pages
                query = "SELECT thread_id, item_type, length(CAST(item_json AS BLOB)) FROM thread_items"
                sizes, images = Counter(), Counter()
                for tid, kind, size in db.execute(
                    query + (" WHERE thread_id=?" if thread else ""), (thread,) if thread else ()
                ):
                    sizes[tid] += size
                    if kind == "imageGeneration":
                        images[tid] += size
                positions = {tid: (offset, ordinal) for tid, offset, ordinal in db.execute(
                    "SELECT thread_id, next_rollout_byte_offset, next_rollout_ordinal "
                    "FROM thread_history_projection_state" + (" WHERE thread_id=?" if thread else ""),
                    (thread,) if thread else (),
                )}
                totals.append(dict(home=home.name, db=path.name, bytes=total, free_bytes=free,
                                   item_bytes=sum(sizes.values()), image_bytes=sum(images.values())))
                for tid, size in sizes.items():
                    rows.append(Projection(home, path, tid, size, images[tid], positions.get(tid, (0, 0))))
    return rows, totals


def compact_snapshot(api, db, tid, layout):
    """Keep turn fields for the monotonic status check, digest the large item bodies."""
    result = {}
    for table, keys in api.HISTORY_TABLES.items():
        fields = layout[table]
        body = fields.index("item_json") if "item_json" in fields else None
        rows = {}
        for raw in db.execute(f"SELECT {', '.join(fields)} FROM {table} WHERE thread_id=?", (tid,)):
            key = tuple(raw[fields.index(k)] for k in keys)
            if key in rows:
                raise ValueError("分页历史主键重复")
            row = list(raw)
            if body is not None:
                if not isinstance(row[body], str):
                    raise ValueError("分页项目内容损坏")
                row[body] = hashlib.sha256(row[body].encode()).digest()
            rows[key] = tuple(row)
        result[table] = rows
    return result


def signature(path):
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def shared_file(api, record, catalog):
    paths = catalog.get(record.tid, ())
    if len(paths) != 1 or paths[0][1]:
        raise ValueError("正文缺失、重复或已归档")
    path = paths[0][0].resolve(strict=True)
    with path.open("rb") as stream:
        header = json_object(stream.readline(), "正文头部损坏")
    meta = header.get("payload")
    if (header.get("type") != "session_meta" or not isinstance(meta, dict) or meta.get("id") != record.tid
            or meta.get("thread_source") != "user" or meta.get("history_mode") != "paginated"):
        raise ValueError("仅支持已确认的分页主会话")
    if api.find_history_dbs(record.home) != [record.db]:
        raise ValueError("存在多个历史库版本")
    with closing(api.open_sqlite_ro(api.find_state_db(record.home))) as db:
        row = db.execute("SELECT rollout_path,thread_source,history_mode,archived FROM threads WHERE id=?",
                         (record.tid,)).fetchone()
        if (not row or tuple(row[1:]) != ("user", "paginated", 0) or not row[0]
                or not Path(row[0]).is_absolute() or Path(row[0]).resolve() != path):
            raise ValueError("线程类型或正文索引不一致")
    return path


def verify_prefix(api, record, dest, donor, source, path):
    layout = compatible_history_layout(api.history_layout(dest), api.history_layout(source))
    if layout is None or not all(layout.values()):
        raise ValueError("分页历史结构不一致")
    before = compact_snapshot(api, dest, record.tid, layout)
    after = compact_snapshot(api, source, record.tid, layout)
    if (api.projection_position(before, layout) != record.position
            or api.projection_position(after, layout) != donor.position
            or min(record.position) <= 0 or any(a > b for a, b in zip(record.position, donor.position))
            or donor.position[0] != path.stat().st_size):
        raise ValueError("历史游标已变化或缺少完整副本")
    if not before["thread_items"] or not api.extends_history(before, after, layout):
        raise ValueError("包含独有内容或历史冲突")
    if before["thread_realtime_items"] or after["thread_realtime_items"]:
        raise ValueError("保留实时会话")
    last = source.execute("SELECT status FROM thread_turns WHERE thread_id=? "
                          "ORDER BY rollout_ordinal DESC LIMIT 1", (record.tid,)).fetchone()
    if not last or last[0] not in ("completed", "interrupted", "failed"):
        raise ValueError("最后一轮未结束或状态未知")
