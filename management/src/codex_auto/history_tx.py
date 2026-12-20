"""Transactional history eviction. Keep the rollout, thread index and newest projection."""

from __future__ import annotations

import shutil
import sqlite3
from contextlib import ExitStack, closing, contextmanager

from codexdeck_management.session.history import (
    PROJECTION_TABLE,
    compatible_history_layout,
    write_projection,
)

from .history_plan import _check_images, _goal_guard, _position_rank, image_evidence
from .history_space import (
    Projection,
    compact_snapshot,
    is_primary_home,
    shared_file,
    signature,
    verify_prefix,
)
from .sqlite_space import compact, disk_bytes

HISTORY_ERRORS = (OSError, ValueError, RuntimeError, sqlite3.Error)


@contextmanager
def guarded(api, peers, tid, path, stamp, home, identities):
    with api.history_changes(), ExitStack() as locks:
        for peer in sorted(peers):
            api.check_local_databases(peer)
            locks.enter_context(api.lock_thread_writer(peer, tid))

        def validate():
            for db, key in identities.items():
                if (signature(db)[:2] != key or db.is_symlink() or db.stat().st_nlink != 1
                        or api.find_history_dbs(db.parent) != [db]):
                    raise RuntimeError("分页数据库或版本发生变化")
            if signature(path) != stamp or any((h / "sessions").resolve() !=
                                               (home / "sessions").resolve() for h in peers):
                raise RuntimeError("共享正文发生变化")
            current = {h for h in api.managed_session_homes() if
                       (h / "sessions").resolve() == (home / "sessions").resolve()}
            if current != set(peers):
                raise RuntimeError("共享 Home 集合发生变化")
            api.require_idle_homes([home])

        validate()
        yield validate


def _check_triggers(db):
    # The native trigger is redundant for our four-table delete. Match its entire
    # definition, never trust the name alone or arbitrary trigger side effects.
    allowed = ("CREATE TRIGGER thread_realtime_items_projection_cleanup "
               "AFTER DELETE ON thread_history_projection_state BEGIN "
               "DELETE FROM thread_realtime_items WHERE thread_id = OLD.thread_id; END")
    for sql, in db.execute("SELECT sql FROM sqlite_schema WHERE type='trigger'"):
        if not sql or " ".join(sql.split()) != allowed:
            raise ValueError("历史库含未知触发器")


def _check_tables(db, tables, *, deleting=False):
    for name, sql in db.execute("SELECT name, sql FROM sqlite_schema WHERE type IN ('table', 'view')"):
        if name.lower() in tables and (not sql or not sql.upper().startswith("CREATE TABLE ")):
            raise ValueError("分页历史表类型不兼容")
        if deleting:
            quoted = name.replace('"', '""')
            for fk in db.execute(f'PRAGMA foreign_key_list("{quoted}")'):
                if fk[2].lower() in tables and fk[6] not in {"NO ACTION", "RESTRICT"}:
                    raise ValueError("历史库外键可能连带修改其他记录")
    _check_triggers(db)


def _writable(path):
    db = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=3)
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA temp_store=MEMORY")
    return db


def _delete_projection(api, item, catalogs):
    row, donor, path, stamp, peers, identities, images = item
    if is_primary_home(row.home):
        raise ValueError("主 Home 历史受保护")
    if row.home == donor.home or row.db.samefile(donor.db):
        raise ValueError("必须保留独立的完整副本")
    if shutil.disk_usage(row.home).free < row.db.stat().st_size:
        raise RuntimeError("事务所需磁盘空间不足")
    with guarded(api, peers, row.tid, path, stamp, row.home, identities) as validate:
        before = disk_bytes(row.db)
        for copy in (row, donor):
            if shared_file(api, copy, catalogs[copy.home]) != path:
                raise RuntimeError("正文索引发生变化")
        _goal_guard(api, peers, row.tid)
        with closing(api.open_sqlite_ro(donor.db)) as source, closing(_writable(row.db)) as db:
            source.execute("BEGIN")
            with db:
                db.execute("BEGIN IMMEDIATE")
                verify_prefix(api, row, db, donor, source, path)
                _verify_images(source, donor, images)
                _check_tables(db, api.HISTORY_TABLES, deleting=True)
                for table in ("thread_items", "thread_realtime_items", "thread_turns",
                              "thread_history_projection_state"):
                    db.execute(f"DELETE FROM {table} WHERE thread_id=?", (row.tid,))
                validate()
                if is_primary_home(row.home):
                    raise ValueError("主 Home 历史受保护")
        return before


def _verify_images(source, donor, images):
    if tuple(sorted(image_evidence(source, donor).items())) != images:
        raise ValueError("来源图片发生变化")


def _compact(api, item, before):
    row, _, _, _, _, identities, _ = item
    warning = ""
    saved = None
    try:
        with api.history_changes():
            api.check_local_databases(row.home)
            if (row.home not in api.managed_session_homes() or is_primary_home(row.home)
                    or signature(row.db)[:2] != identities[row.db] or row.db.is_symlink()
                    or row.db.stat().st_nlink != 1 or api.find_history_dbs(row.home) != [row.db]):
                raise RuntimeError("压缩目标 Home 或分页数据库发生变化")
            try:
                api.require_idle_homes([row.home])
                if shutil.disk_usage(row.home).free < 3 * row.db.stat().st_size:
                    raise RuntimeError("压缩所需磁盘空间不足")
                with closing(_writable(row.db)) as db:
                    compact(db)
            finally:
                if signature(row.db)[:2] != identities[row.db]:
                    raise RuntimeError("压缩后分页数据库发生变化")
                saved = before - disk_bytes(row.db)
    except HISTORY_ERRORS as exc:
        warning = f"分页清理已提交，请检查数据库压缩状态：{exc}"
    return dict(home=row.home.name, db=row.db.name, saved_bytes=saved, warning=warning)


def evict(api, item):
    row, donor, *_ = item
    catalogs = api.session_catalogs([row.home, donor.home])
    return _compact(api, item, _delete_projection(api, item, catalogs))


def describe_target(item):
    row, donor = item[:2]
    return dict(home=row.home.name, thread=row.tid, keep=donor.home.name,
                bytes=row.size, image_bytes=row.images)


def evict_batch(api, items):
    """Commit each approved projection independently, then compact each touched database once."""
    if not items:
        return [], []
    homes = list(dict.fromkeys(copy.home for item in items for copy in item[:2]))
    catalogs = api.session_catalogs(homes)
    targets, databases = [], {}
    for item in items:
        row = item[0]
        target = dict(describe_target(item), committed=False)
        try:
            before = _delete_projection(api, item, catalogs)
        except HISTORY_ERRORS as exc:
            target["error"] = str(exc)
        else:
            target["committed"] = True
            databases.setdefault(item[5][row.db], (item, before))
        targets.append(target)
    return targets, [_compact(api, item, before) for item, before in databases.values()]


def plan_restore(api, home, tid, homes, records):
    root = (home / "sessions").resolve()
    peers = [h for h in homes if (h / "sessions").resolve() == root]
    sources = [r for r in records if r.tid == tid and r.home in peers and r.home != home]
    targets = api.find_history_dbs(home)
    if len(targets) != 1 or not sources:
        raise ValueError("需要目标本地历史库及同一正文的完整来源")
    donor = max(sources, key=_position_rank)
    target = Projection(home, targets[0], tid, 0, 0, (0, 0))
    if target.db.samefile(donor.db):
        raise ValueError("历史数据库必须独立")
    catalogs = api.session_catalogs([home, donor.home])
    path = shared_file(api, donor, catalogs[donor.home])
    stamp = signature(path)
    if donor.position[0] != stamp[2] or shared_file(api, target, catalogs[home]) != path:
        raise ValueError("需要最新且一致的共享正文")
    with closing(api.open_sqlite_ro(donor.db)) as source:
        images = _check_images(source, donor, path)
    info = dict(home=home.name, thread=tid, source=donor.home.name, bytes=donor.size)
    with closing(api.open_sqlite_ro(target.db)) as db:
        with closing(api.open_sqlite_ro(donor.db)) as source:
            layout = compatible_history_layout(api.history_layout(source), api.history_layout(db))
            if layout is None or not all(layout.values()):
                raise ValueError("分页历史结构不一致")
        for table in api.HISTORY_TABLES:
            if db.execute(f"SELECT 1 FROM {table} WHERE thread_id=? LIMIT 1", (tid,)).fetchone():
                raise ValueError("目标历史非空，拒绝覆盖")
    identities = {db: signature(db)[:2] for db in (target.db, donor.db)}
    return info, (target, donor, path, stamp, peers, identities, images)


def execute_restore(api, item):
    target, donor, path, stamp, peers, identities, images = item
    home, tid = target.home, target.tid
    if shutil.disk_usage(home).free < donor.size * 3:
        raise RuntimeError("恢复空间不足")
    with guarded(api, peers, tid, path, stamp, home, identities) as validate, closing(
        api.open_sqlite_ro(donor.db)
    ) as source, closing(_writable(target.db)) as db, db:
        catalogs = api.session_catalogs([target.home, donor.home])
        for copy in (target, donor):
            if shared_file(api, copy, catalogs[copy.home]) != path:
                raise RuntimeError("正文索引发生变化")
        source.execute("BEGIN")
        db.execute("BEGIN IMMEDIATE")
        target_layout = api.history_layout(db)
        layout = compatible_history_layout(api.history_layout(source), target_layout)
        if layout is None or not all(layout.values()):
            raise ValueError("分页历史结构不一致")
        _check_tables(db, api.HISTORY_TABLES)
        original = compact_snapshot(api, source, tid, layout)
        if (not original["thread_items"] or original["thread_realtime_items"]
                or api.projection_position(original, layout) != donor.position):
            raise ValueError("来源游标已变化")
        _verify_images(source, donor, images)
        if any(compact_snapshot(api, db, tid, layout).values()):
            raise RuntimeError("目标历史已变化")
        for table, columns in layout.items():
            if not all(name.isidentifier() for name in columns):
                raise ValueError("未知的分页历史字段")
            fields = ",".join(columns)
            data = source.execute(f"SELECT {fields} FROM {table} WHERE thread_id=?", (tid,))
            if table == PROJECTION_TABLE:
                write_projection(db, columns, target_layout[table], data.fetchone())
                continue
            db.executemany(f"INSERT OR ABORT INTO {table} ({fields}) VALUES ({','.join('?' * len(columns))})", data)
        if compact_snapshot(api, db, tid, layout) != original:
            raise RuntimeError("恢复校验失败")
        validate()


def restore(api, home, tid, homes, records, *, execute):
    """Refill an empty local projection from an intact peer, without invoking a model."""
    info, item = plan_restore(api, home, tid, homes, records)
    if execute:
        execute_restore(api, item)
    return info
