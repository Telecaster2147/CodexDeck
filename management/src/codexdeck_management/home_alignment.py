"""Create private indexes from the shared library before publishing a new Home."""

import os
import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from . import sessions as api


def _donors(peers, catalog, parents):
    rows, edges = {}, {}
    for peer in peers:
        api.check_local_databases(peer)
        db = api.local_state_db(peer)
        if db is None:
            continue
        with closing(api.open_sqlite_ro(db)) as conn:
            conn.execute("BEGIN")
            columns = {row[1] for row in conn.execute("PRAGMA table_info(threads)")}
            fields = [key for key in api.SPAWN_THREAD_FIELDS if key in columns]
            if not {"id", "rollout_path", "updated_at"} <= columns:
                continue
            valid = set()
            for row in conn.execute(f"SELECT {', '.join(fields)} FROM threads"):
                tid = row["id"]
                if tid not in catalog or not row["rollout_path"]:
                    continue
                path, archived = catalog[tid][0]
                if Path(row["rollout_path"]).resolve() != path:
                    continue
                valid.add(tid)
                if tid not in rows or row["updated_at"] > rows[tid]["updated_at"]:
                    rows[tid] = dict(row, archived=int(archived))
            if parents and any(col[1] == "status" for col in conn.execute("PRAGMA table_info(thread_spawn_edges)")):
                for child, parent, status in conn.execute(
                    "SELECT child_thread_id,parent_thread_id,status FROM thread_spawn_edges"
                ):
                    if child in valid and parents.get(child) == parent:
                        edges.setdefault(child, status)
    return rows, edges


def _bootstrap(target, binary, catalog, missing):
    # Never let native backfill run against live links or retain its caches.
    with tempfile.TemporaryDirectory(dir=target, prefix=".schema-") as directory:
        scratch = Path(directory)
        for tid in missing:
            path, archived = catalog[tid][0]
            folder = scratch / ("archived_sessions" if archived else "sessions")
            folder.mkdir(exist_ok=True)
            shutil.copyfile(path, folder / path.name)
        with api.AppServerClient(binary, scratch, timeout=60) as client:
            for archived in (False, True):
                client._rpc("thread/list", {"archived": archived, "limit": 100})
        if missing:
            api.rebuild_session_index(scratch, binary, api.missing_session_ids(scratch, missing))
        for source in (api.find_state_db(scratch), scratch / "goals_1.sqlite"):
            if not source.is_file():
                raise ValueError("原生 Codex 未建立所需索引库")
            with closing(api.open_sqlite_ro(source)) as src, closing(sqlite3.connect(target / source.name)) as dst:
                src.backup(dst)


def _finish_index(target, catalog, parents, edges):
    db = api.find_state_db(target)
    provider, _ = api.detect_target_provider(target)
    with closing(sqlite3.connect(db)) as conn, conn:
        columns = {col[1] for col in conn.execute("PRAGMA table_info(threads)")}
        clear = "".join(f", {key}=NULL" for key in ("creator_account_id", "creator_user_id") if key in columns)
        conn.executemany(
            f"UPDATE threads SET rollout_path=?, archived=?, model_provider=?{clear} WHERE id=?",
            [(str(items[0][0]), int(items[0][1]), provider, tid) for tid, items in catalog.items()],
        )
        for child, parent in parents.items():
            conn.execute("INSERT OR IGNORE INTO thread_spawn_edges(parent_thread_id,child_thread_id,status) "
                         "VALUES(?,?,?)", (parent, child, edges.get(child, "open")))
        actual = dict(conn.execute("SELECT child_thread_id,parent_thread_id FROM thread_spawn_edges"))
        if any(actual.get(child) != parent for child, parent in parents.items()):
            raise ValueError("子代理关系核对失败")
        if {row[0] for row in conn.execute("SELECT id FROM threads")} != catalog.keys():
            raise ValueError("会话索引不完整")
        if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("新 Home 索引校验失败")


def initialize(target: Path, primary: Path, binary: Path) -> None:
    """Only call on unpublished staging directories, under the Home creation lock."""
    with api.session_changes():
        api.check_local_databases(target)
        catalog = api.session_files(primary)
        if not catalog:
            return
        identities = {}
        for tid, items in catalog.items():
            identities[tid] = items[0][0].stat()
            if (len(items) != 1 or api._rollout_metadata(items[0][0]).get("id") != tid
                    or not items[0][0].resolve().is_relative_to(primary)):
                raise ValueError(f"共享会话重复或缺少有效元数据：{tid}")
        _, parents = api.plan_spawn_index(primary, None)
        peers = [peer for peer in api.managed_session_homes() if api.library_key(peer) == api.library_key(primary)]
        rows, edges = _donors(peers, catalog, parents)
        _bootstrap(target, binary, catalog, catalog.keys() - rows.keys())
        api.import_missing_indexes(target, set(catalog), rows, catalog)
        _finish_index(target, catalog, parents, edges)
        _, names = api.collect_thread_names(peers)
        names = {tid: {key: entry[key] for key in ("id", "thread_name", "updated_at")}
                 for tid, entry in names.items() if tid in catalog}
        api.align_thread_names(target, names, {}, execute=True)
        goals = api.sync_goal_catalog(peers, catalog, persist=False)
        api.sync_goals(target, goals, binary, execute=True, catalog=catalog, lock_target_thread=True)
        if api.align_thread_names(target, names, api.read_thread_names(target), execute=False):
            raise ValueError("会话名称回读失败")
        if api.sync_goals(target, goals, None, execute=False, catalog=catalog):
            raise ValueError("Goal 回读失败")
        # Active writers may append. Reject removal, replacement or truncation.
        for tid, before in identities.items():
            after = catalog[tid][0][0].stat()
            if not os.path.samestat(before, after) or after.st_size < before.st_size:
                raise ValueError("共享会话正文已替换或截断，请重试")
        if api.session_files(primary) != catalog:
            raise ValueError("共享会话清单发生变化，请重试")
