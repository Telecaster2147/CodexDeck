"""Cross-window at-most-once claims and non-sensitive recovery receipts."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from contextlib import closing
from hashlib import sha256

from codexdeck.xdg import private_directory

from .constants import auto_directory
from .storage import write_auto_config


def _key(*parts):
    return sha256(json.dumps(parts).encode()).hexdigest()


def _directory():
    return auto_directory() / "recovery"


def claim(thread: str, turn: str) -> bool:
    """Commit before sending. Never replay an ambiguous transport failure."""
    if not thread or not turn:
        return False
    try:
        path = private_directory(_directory()) / "claims.sqlite"
        if path.is_symlink():
            return False
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        with closing(sqlite3.connect(path, timeout=.2)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS claims (id TEXT PRIMARY KEY)")
            return db.execute("INSERT OR IGNORE INTO claims VALUES (?)",
                              (_key(thread, turn),)).rowcount == 1
    except (OSError, sqlite3.Error):
        return False


_LABELS = {
    "verified": ("已核对 Persistent", "Persistent verified"),
    "unverified": ("Persistent 未确认", "Persistent unverified"),
    "manual": ("等待手动续接", "Manual resume required"),
    "native": ("原生已在运行", "Native turn active"),
    "pending": ("续接等待回执", "Awaiting resume receipt"),
    "accepted": ("已确认续跑", "Continuation confirmed"),
    "fallback": ("已允许降级", "Fallback permitted"),
    "uncertain": ("续接未确认", "Continuation unconfirmed"),
}


def record(thread, status):
    try:
        write_auto_config(_directory() / _key(thread), {"status": status, "time": time.time()})
    except OSError:
        pass


def recovery_label(thread_id: str, language: str) -> str:
    """Expose only a recent receipt, never infer the current runtime from it."""
    try:
        data = json.loads((_directory() / _key(thread_id)).read_bytes())
        if 0 <= time.time() - data["time"] < 300:
            return _LABELS[data["status"]][language == "en"]
    except (OSError, TypeError, KeyError, ValueError):
        pass
    return ""
