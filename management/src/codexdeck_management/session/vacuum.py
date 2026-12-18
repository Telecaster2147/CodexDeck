"""Measure allocated SQLite pages and compact one approved database per lock."""

import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

from codex_auto.sqlite_space import allocated_bytes, compact, disk_bytes

from .. import sessions


def scope(args):
    homes = [args.codex_home]
    if args.all_homes:
        homes.extend(sessions.managed_session_homes())
    return list(dict.fromkeys(homes))


def _paths(home):
    sessions.check_local_databases(home)
    state = sessions.local_state_db(home)
    return ([state] if state else []) + sessions.find_history_dbs(home)


def _inspect(path):
    with closing(sessions.open_sqlite_ro(path)) as db:
        pages = db.execute("PRAGMA freelist_count").fetchone()[0]
        size = db.execute("PRAGMA page_size").fetchone()[0]
    info = path.stat()
    allocated, wal = allocated_bytes(path)
    return dict(path=str(path), identity=[info.st_dev, info.st_ino], bytes=allocated + wal,
                db_bytes=allocated, wal_bytes=wal, estimated_reclaim=pages * size)


def _compact(args, homes, row):
    path = Path(row["path"])
    with sessions.history_changes():
        if set(homes) != set(scope(args)) or path not in _paths(path.parent) or row != _inspect(path):
            raise RuntimeError("压缩目标发生变化，请重新预览")
        sessions.require_idle_homes([path.parent])
        if shutil.disk_usage(path.parent).free < 3 * max(row["bytes"], path.stat().st_size):
            raise RuntimeError("压缩所需磁盘空间不足")
        with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=0)) as db:
            compact(db)
        info = path.stat()
        if [info.st_dev, info.st_ino] != row["identity"]:
            raise RuntimeError("数据库已被替换")
        after = disk_bytes(path)
        row.update(compacted=True, after_bytes=after, saved=row["bytes"] - after)


def run(args):
    homes = scope(args)
    rows = [_inspect(path) for home in homes for path in _paths(home)]
    result = dict(targets=rows)
    failed = []
    if args.execute:
        if rows != getattr(args, "approved_vacuum", rows):
            raise RuntimeError("压缩范围发生变化，请重新预览")
        sessions.require_idle_homes(homes)
        for row in rows:
            try:
                _compact(args, homes, row)
            except (OSError, RuntimeError, ValueError, sqlite3.Error) as error:
                row.update(compacted=False, error=str(error))
                failed.append(dict(path=row["path"], error=str(error)))
        result.update(failed=failed, saved=sum(row.get("saved", 0) for row in rows))
    else:
        result["running"] = [pid for hits in sessions.scan_codex_homes(homes).values() for pid, _ in hits]
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        print("SQLite VACUUM", "执行" if args.execute else "仅预览，退出 Codex 后加 -e 执行")
        if not rows:
            print("没有可压缩的本地 SQLite 数据库。")
        for row in rows:
            print(f"{row['path']} · 分配 {row['bytes']} B · WAL {row['wal_bytes']} B ·", end=" ")
            if not args.execute:
                print(f"空闲页 {row['estimated_reclaim']} B")
            elif row["compacted"]:
                print(f"净回收 {row['saved']} B")
            else:
                print(row["error"])
        if result.get("running"):
            print("正在运行的 PID", *result["running"])
        if args.execute:
            print(f"压缩成功的数据库合计净回收 {result['saved']} B")
    return 2 if failed else 0
