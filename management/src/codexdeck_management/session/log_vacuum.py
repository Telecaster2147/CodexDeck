"""Compact one explicitly approved, idle native log database in place."""

import sqlite3
from contextlib import closing
from pathlib import Path

from codex_auto.sqlite_space import compact, disk_bytes

from .. import sessions
from .guards import MaintenanceBusy, digest
from .log_preview import NAME, busy_logs, inspect_logs, measure, reason, reject_aliases, stamp
from .log_schema import verify_logs


def _execute(home, token):
    row = inspect_logs([home])[0]
    if row["status"] != "ready":
        raise RuntimeError(row["status"])
    path = home / NAME
    if blocked := busy_logs([home]):
        raise RuntimeError(blocked[home])
    snapshot = stamp(home)
    if row.pop("token") != token or digest([row, snapshot]) != token:
        raise RuntimeError("changed")
    before = row["bytes"]
    uri = path.as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True, timeout=0)) as db:
        if db.execute("PRAGMA locking_mode=EXCLUSIVE").fetchone() != ("exclusive",):
            raise RuntimeError("busy")
        db.execute("PRAGMA trusted_schema=OFF")
        # Keep SQLite's exclusive lock across the commit required before VACUUM.
        db.execute("BEGIN EXCLUSIVE")
        db.commit()
        original = verify_logs(db)
        status, estimate = measure(db, path, before)
        if status != "ready":
            raise RuntimeError(status)
        if estimate != row["estimated_reclaim"] or stamp(home)[:2] != snapshot[:2]:
            raise RuntimeError("changed")
        reject_aliases(home, [])
        compact(db)
        if verify_logs(db) != original:
            raise RuntimeError("invalid")
    current = stamp(home)
    if current[0] != snapshot[0] or current[1][:2] != snapshot[1][:2]:
        raise RuntimeError("changed")
    after = disk_bytes(path)
    return dict(saved=before - after, before_bytes=before, after_bytes=after)


def compact_log(home: Path, token: str) -> dict:
    try:
        if blocked := busy_logs([home]):
            raise RuntimeError(blocked[home])
        if any(stamp(home)[2:]):
            raise RuntimeError("busy")
        with sessions.history_changes():
            return _execute(home, token)
    except MaintenanceBusy:
        raise RuntimeError("busy") from None
    except (OSError, ValueError, sqlite3.Error, RuntimeError) as error:
        raise RuntimeError(reason(error)) from None
