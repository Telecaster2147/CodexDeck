"""Retire native turn metadata only with evidence from a verified session deletion."""

from __future__ import annotations

import hashlib
import sqlite3
import stat
from collections.abc import Iterable
from contextlib import closing
from pathlib import Path

from .guards import digest, identity
from .store import open_sqlite_ro

CACHE_NAME = "turn_metadata_1.sqlite"
FORMAT = 4096
_TABLES = {
    "turns": """
        CREATE TABLE turns (
            id INTEGER PRIMARY KEY,
            rollout TEXT NOT NULL, turn_id TEXT NOT NULL,
            position INTEGER NOT NULL, final_agent_ordinal INTEGER,
            UNIQUE(rollout,turn_id)
        )
    """,
    "facts": """
        CREATE TABLE facts (
            turn INTEGER NOT NULL REFERENCES turns(id) ON DELETE CASCADE,
            ordinal INTEGER NOT NULL, fact_index INTEGER NOT NULL, item_id TEXT,
            payload BLOB,
            PRIMARY KEY(turn,ordinal,fact_index)
        )
    """,
}
_EMPTY = hashlib.sha256().hexdigest()


def _local_file(path: Path) -> bool:
    for suffix in ("", "-wal", "-shm", "-journal"):
        try:
            info = path.with_name(path.name + suffix).lstat()
        except FileNotFoundError:
            if not suffix:
                return False
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            return False
    return True


def _known_format(conn: sqlite3.Connection) -> bool:
    if conn.execute("PRAGMA user_version").fetchone()[0] != FORMAT:
        return False
    tables = dict(conn.execute(
        "SELECT name, sql FROM sqlite_schema WHERE type != 'index' AND name NOT GLOB 'sqlite_*'"
    ))
    return tables.keys() == _TABLES.keys() and all(
        "".join(sql.lower().split()) == "".join(_TABLES[name].lower().split())
        for name, sql in tables.items()
    )


def _signatures(conn: sqlite3.Connection, ids: Iterable[str]) -> dict[str, str]:
    result = {}
    for tid in ids:
        signature = hashlib.sha256()
        turns = conn.execute("SELECT * FROM turns WHERE rollout = ? ORDER BY id", (tid,))
        for turn in turns:
            signature.update(digest(tuple(turn)).encode("ascii"))
            facts = conn.execute(
                "SELECT * FROM facts WHERE turn = ? ORDER BY ordinal, fact_index", (turn[0],)
            )
            for fact in facts:
                signature.update(digest(tuple(fact)).encode("ascii"))
        result[tid] = signature.hexdigest()
    return result


def snapshot(home: Path, ids: Iterable[str]) -> dict:
    """Capture only identity and digest of existing, known-format cache rows."""
    ids = set(ids)
    path = home / CACHE_NAME
    if not ids or not _local_file(path):
        return {}
    version = list(identity(path, version=False))
    with closing(open_sqlite_ro(path)) as conn:
        conn.execute("BEGIN")
        if not _known_format(conn):
            return {}
        rows = _signatures(conn, ids)
    if not _local_file(path) or version != list(identity(path, version=False)):
        return {}
    return {"identity": version, "rows": {tid: sig for tid, sig in rows.items() if sig != _EMPTY}}


def changed(home: Path, expected: dict, ids: Iterable[str]) -> set[str]:
    rows = expected.get("rows", {})
    relevant = rows.keys() & set(ids)
    if not relevant:
        return set()
    current = snapshot(home, relevant)
    if current.get("identity") != expected.get("identity"):
        return relevant
    return {tid for tid in relevant if current["rows"].get(tid, rows[tid]) != rows[tid]}


def finish(home: Path, expected: dict, ids: Iterable[str]) -> None:
    rows = expected.get("rows", {})
    relevant = rows.keys() & set(ids)
    if not relevant:
        return
    path = home / CACHE_NAME
    if not _local_file(path) or list(identity(path, version=False)) != expected["identity"]:
        raise RuntimeError("回合元数据缓存已变化，请重新预览。")
    uri = path.absolute().as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True, timeout=5)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("BEGIN IMMEDIATE")
        if (not _local_file(path) or list(identity(path, version=False)) != expected["identity"]
                or not _known_format(conn)):
            raise RuntimeError("回合元数据缓存已变化，请重新预览。")
        current = _signatures(conn, relevant)
        if any(sig not in (_EMPTY, rows[tid]) for tid, sig in current.items()):
            raise RuntimeError("回合元数据缓存已变化，请重新预览。")
        conn.executemany("DELETE FROM turns WHERE rollout = ?", ((tid,) for tid in relevant))
