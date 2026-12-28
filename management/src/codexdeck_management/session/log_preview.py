"""Inspect native log candidates without creating journal or WAL sidecars."""

import os
import shutil
import sqlite3
import stat
from contextlib import closing
from pathlib import Path

from codex_auto.sqlite_space import disk_bytes

from .guards import digest
from .log_occupancy import busy_logs
from .log_schema import check_schema
from .scope import check_local_databases, registered_homes

NAME = "logs_2.sqlite"
MIN_FREE = 32 * 1024**2


def reason(error):
    if isinstance(error, RuntimeError) and str(error) in {
        "unsupported", "busy", "unsafe", "missing", "changed", "space", "invalid",
        "small", "active", "unverified",
    }:
        return str(error)
    if isinstance(error, sqlite3.Error):
        if getattr(error, "sqlite_errorcode", 0) & 255 in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            return "busy"
        return "invalid"
    return "unsafe"


def stamp(home):
    if not home.is_absolute() or home.resolve() != home or home.stat().st_uid != os.getuid():
        raise RuntimeError("unsafe")
    check_local_databases(home)
    allowed = {NAME + suffix for suffix in ("", "-wal", "-shm", "-journal")}
    if any(path.name not in allowed for path in home.glob("logs_*.sqlite*")):
        raise RuntimeError("unsupported")
    parent = home.stat()
    result = [(str(home), parent.st_dev, parent.st_ino)]
    for suffix in ("", "-wal", "-shm", "-journal"):
        try:
            info = (home / (NAME + suffix)).lstat()
        except FileNotFoundError:
            if not suffix:
                raise RuntimeError("missing") from None
            result.append(None)
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
            raise RuntimeError("unsafe")
        result.append((info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))
    return result


def reject_aliases(home, homes):
    root = Path.home() / ".multicodex"
    others = set(homes) | registered_homes() | {Path.home() / ".codex"}
    if root.is_dir():
        others.update(path for path in root.iterdir() if path.is_dir())
    for other in others - {home}:
        try:
            if (other / NAME).samefile(home / NAME):
                raise RuntimeError("unsafe")
        except FileNotFoundError:
            continue


def measure(db, path, allocated):
    check_schema(db)
    size = db.execute("PRAGMA page_size").fetchone()[0]
    pages = db.execute("PRAGMA page_count").fetchone()[0]
    free = db.execute("PRAGMA freelist_count").fetchone()[0]
    if not 0 <= free < pages or size * pages != path.stat().st_size:
        raise RuntimeError("invalid")
    if free * size < MIN_FREE or free * 4 < pages:
        return "small", free * size
    if shutil.disk_usage(path.parent).free < 3 * max(allocated, size * pages):
        return "space", free * size
    return "ready", free * size


def inspect_logs(homes: list[Path]) -> list[dict]:
    blocked = busy_logs(homes)
    rows = []
    for home in homes:
        path = home / NAME
        row = dict(home=str(home), bytes=0, estimated_reclaim=0)
        rows.append(row)
        try:
            snapshot = stamp(home)
            row["bytes"] = disk_bytes(path)
            if home in blocked:
                row["status"] = blocked[home]
                continue
            reject_aliases(home, homes)
            if any(snapshot[2:]):
                raise RuntimeError("busy")
            uri = path.as_uri() + "?mode=ro&immutable=1"
            with closing(sqlite3.connect(uri, uri=True, timeout=0)) as db:
                row["status"], row["estimated_reclaim"] = measure(db, path, row["bytes"])
            if snapshot != stamp(home):
                raise RuntimeError("changed")
            if row["status"] == "ready":
                row["token"] = digest([row, snapshot])
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
            row["status"] = reason(error)
    return rows
