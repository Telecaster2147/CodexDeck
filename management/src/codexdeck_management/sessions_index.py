"""Thread names, portable records and rollout location repair."""

from __future__ import annotations

import os
import sqlite3
import time
import tomllib
from contextlib import closing
from pathlib import Path

from codexdeck_management import thread_names

from .sessions_catalog import session_files
from .sessions_rpc import AppServerClient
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
