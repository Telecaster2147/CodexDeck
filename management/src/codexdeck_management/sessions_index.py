"""Thread names, portable records and rollout location repair."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import time
import tomllib
from contextlib import closing
from pathlib import Path

from codexdeck_management import thread_names

from .sessions_catalog import home_map, session_files
from .sessions_rpc import AppServerClient
from .sessions_spawn import SPAWN_THREAD_FIELDS
from .sessions_store import local_state_db, open_sqlite_ro


def missing_session_ids(home: Path, catalog=None) -> set[str]:
    expected = set(session_files(home) if catalog is None else catalog)
    db = local_state_db(home)
    if db is None or not expected:
        return expected
    with closing(open_sqlite_ro(db)) as conn:
        return expected.difference(row[0] for row in conn.execute("SELECT id FROM threads"))


def repair_rollout_locations(home: Path, *, execute: bool, catalog=None) -> int:
    db = local_state_db(home)
    if db is None:
        return 0
    files = session_files(home) if catalog is None else catalog
    with closing(open_sqlite_ro(db)) as conn:
        rows = conn.execute("SELECT id, rollout_path, archived FROM threads").fetchall()
    fixes = []
    for tid, raw, archived in rows:
        if len(files.get(tid, [])) != 1:
            continue
        path, on_disk_archived = files[tid][0]
        if raw == str(path) and archived == on_disk_archived:
            continue
        if not raw or not Path(raw).is_file() or Path(raw).resolve() != path.resolve() or archived != on_disk_archived:
            fixes.append((str(path), int(on_disk_archived), tid))
    if execute and fixes:
        with closing(sqlite3.connect(db, timeout=5)) as conn, conn:
            columns = {row[1] for row in conn.execute("PRAGMA table_info(threads)")}
            conn.executemany("UPDATE threads SET rollout_path=?, archived=? WHERE id=?", fixes)
            if "archived_at" in columns:
                conn.executemany("UPDATE threads SET archived_at=NULL WHERE id=?",
                                 [(tid,) for _, flag, tid in fixes if not flag])
    return len(fixes)


def rebuild_session_index(home: Path, binary: Path, missing: set[str]) -> None:
    if not missing:
        return
    if os.environ.get("CODEX_SQLITE_HOME"):
        raise ValueError("请取消 CODEX_SQLITE_HOME 覆盖后更新本地索引")
    config = home / "config.toml"
    if config.exists() and "sqlite_home" in tomllib.loads(config.read_text(encoding="utf-8")):
        raise ValueError(f"请先取消 sqlite_home 覆盖：{config}")
    db = local_state_db(home)
    if db is not None:
        if db.is_symlink():
            raise ValueError(f"数据库须位于各自 Home 内：{db}")
        with sqlite3.connect(db, timeout=5) as conn:
            # Native Codex recreates a missing singleton in the pending state.
            conn.execute("DELETE FROM backfill_state WHERE id = 1")
    with AppServerClient(binary, home, timeout=120) as client:
        for archived in (False, True):
            client._rpc("thread/list", {"archived": archived, "limit": 100})
        deadline = time.monotonic() + 15
        while True:
            # Poll SQLite only. Validate the live library once backfill catches up.
            remaining = missing_session_ids(home, missing)
            if not remaining:
                remaining = missing_session_ids(home)
            if not remaining:
                return
            if time.monotonic() >= deadline:
                raise RuntimeError(f"{home} 仍缺少 {len(remaining)} 个会话索引："
                                   + ", ".join(sorted(remaining)[:3]))
            time.sleep(0.2)


def read_thread_names(home: Path) -> dict[str, dict[str, str]]:
    return {tid: rows[-1] for tid, rows in thread_names.history(home).items()}


def align_thread_names(home: Path, authoritative, local, *, execute: bool) -> int:
    db = local_state_db(home)
    if db is None or not authoritative:
        return 0
    with closing(open_sqlite_ro(db)) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(threads)")}
        if "name" not in columns:
            return 0
        rows = {}
        ids = list(authoritative)
        for start in range(0, len(ids), 400):
            chunk = ids[start:start + 400]
            marks = ",".join("?" for _ in chunk)
            rows.update(conn.execute(f"SELECT id, name FROM threads WHERE id IN ({marks})", chunk))
    index_updates = [
        entry for thread_id, entry in authoritative.items()
        if thread_id in rows and local.get(thread_id) != entry
    ]
    db_updates = [
        (entry["thread_name"], thread_id) for thread_id, entry in authoritative.items()
        if thread_id in rows and rows[thread_id] != entry["thread_name"]
    ]
    if execute and index_updates:
        index = home / "session_index.jsonl"
        if index.is_symlink():
            raise ValueError(f"会话名称索引须位于各自 Home 内：{index}")
        original = index.read_bytes() if index.exists() else b""
        if original and not original.endswith(b"\n"):
            original += b"\n"
        with tempfile.NamedTemporaryFile(dir=home, delete=False) as stream:
            staged = Path(stream.name)
            try:
                stream.write(original)
                for entry in index_updates:
                    stream.write((json.dumps(entry, ensure_ascii=False) + "\n").encode("utf-8"))
                stream.flush()
                staged.replace(index)
            finally:
                staged.unlink(missing_ok=True)
    if execute and db_updates:
        with closing(sqlite3.connect(db, timeout=5)) as conn, conn:
            conn.executemany("UPDATE threads SET name = ? WHERE id = ?", db_updates)
    return len({entry["id"] for entry in index_updates} | {thread_id for _, thread_id in db_updates})


def collect_thread_names(homes: list[Path]):
    histories = home_map(homes, thread_names.history)
    indexes = {h: {tid: rows[-1] for tid, rows in records.items()}
               for h, records in histories.items()}
    return indexes, thread_names.resolve(histories)


def scoped_thread_names(homes, catalogs):
    """Partition by physical rollout, including partly shared and independent libraries."""
    histories = home_map(homes, thread_names.history)
    grouped = {}
    for home, names in histories.items():
        for tid, rows in names.items():
            paths = catalogs[home].get(tid, [])
            if len(paths) == 1:
                grouped.setdefault((tid, paths[0][0].resolve()), {})[home] = {tid: rows}
    resolved = {key: thread_names.resolve(group).get(key[0]) for key, group in grouped.items()}
    for home in homes:
        local = {tid: rows[-1] for tid, rows in histories[home].items()}
        names = {}
        conflicts = 0
        for tid, paths in catalogs[home].items():
            if len(paths) != 1:
                continue
            key = (tid, paths[0][0].resolve())
            if key in resolved:
                if resolved[key] is None:
                    conflicts += 1
                else:
                    names[tid] = resolved[key]
        yield home, (local, names, conflicts)


def portable_index_rows(homes, catalog, needed):
    """Only trust a unique shared rollout with matching local metadata."""
    candidates = {}
    for home in homes:
        db = local_state_db(home)
        if not db or not needed:
            continue
        with closing(open_sqlite_ro(db)) as conn:
            columns = {row[1] for row in conn.execute("PRAGMA table_info(threads)")}
            if not {"id", "rollout_path", "thread_source", "source", "updated_at", "archived"} <= columns:
                continue
            for start in range(0, len(needed), 400):
                chunk = needed[start:start + 400]
                marks = ",".join("?" for _ in chunk)
                for row in conn.execute(f"SELECT * FROM threads WHERE id IN ({marks})", chunk):
                    tid = row["id"]
                    if len(catalog.get(tid, [])) != 1 or not row["rollout_path"]:
                        continue
                    path, archived = catalog[tid][0]
                    if Path(row["rollout_path"]).resolve() != path or row["archived"] != archived:
                        continue
                    if row["thread_source"] not in ("user", "guardian_review"):
                        continue
                    if "attached_thread_parent_id" in columns and row["attached_thread_parent_id"]:
                        continue
                    if tid not in candidates or row["updated_at"] > candidates[tid]["updated_at"]:
                        candidates[tid] = dict(row)
    for tid, row in list(candidates.items()):
        path = catalog[tid][0][0]
        with path.open("rb") as stream:
            try:
                meta = json.loads(stream.readline())
            except ValueError:
                del candidates[tid]
                continue
        payload = meta.get("payload") if isinstance(meta, dict) else None
        source = row["source"]
        if isinstance(source, str) and source.startswith("{"):
            try:
                source = json.loads(source)
            except ValueError:
                del candidates[tid]
                continue
        if (not isinstance(payload, dict) or meta.get("type") != "session_meta"
                or payload.get("source") != source
                or payload.get("id") != tid or payload.get("forked_from_id")
                or (row["thread_source"] == "guardian_review" and payload.get("source") != {"subagent": {"other": "guardian"}})
                or (row["thread_source"] == "user" and not isinstance(payload.get("source"), str))):
            del candidates[tid]
    return candidates


def import_missing_indexes(home, missing, candidates, catalog):
    db = local_state_db(home)
    selected = missing & candidates.keys()
    if not db or not selected:
        return 0
    with closing(sqlite3.connect(db.as_uri() + "?mode=rw", uri=True, timeout=5)) as conn, conn:
        conn.execute("PRAGMA foreign_keys=ON")
        columns = {row[1] for row in conn.execute("PRAGMA table_info(threads)")}
        for tid in selected:
            row = candidates[tid]
            fields = [key for key in SPAWN_THREAD_FIELDS if key in columns and key in row]
            values = [str(catalog[tid][0][0]) if key == "rollout_path" else row[key] for key in fields]
            try:
                conn.execute(f"INSERT INTO threads ({', '.join(fields)}) "
                             f"VALUES ({', '.join('?' for _ in fields)}) ON CONFLICT(id) DO NOTHING", values)
            except sqlite3.IntegrityError:
                continue
        return conn.total_changes
