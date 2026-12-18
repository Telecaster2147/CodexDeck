"""Storage support for codex-auto."""

from __future__ import annotations

import fcntl
import json
import re
import sqlite3
import stat
import tempfile
import time
from pathlib import Path
from typing import Any

from codexdeck.xdg import private_directory

from .constants import AUTO_DIR

_LOG_RETENTION = 3 * 24 * 60 * 60
_LOG_TIME_FORMAT = "[%Y-%m-%d %H:%M:%S]"


def latest_log_db(home: Path) -> Path | None:
    versions = []
    for path in home.glob("logs_*.sqlite"):
        match = re.fullmatch(r"logs_(\d+)\.sqlite", path.name)
        if match:
            versions.append((int(match[1]), path))
    return max(versions, default=(0, None))[1]


def log_sequence(db: sqlite3.Connection) -> int | None:
    """Return the native append-only id watermark inside an existing read transaction."""
    try:
        row = db.execute("SELECT seq FROM sqlite_sequence WHERE name='logs'").fetchone()
        columns = db.execute("PRAGMA table_info(logs)").fetchall()
    except sqlite3.Error:
        return None
    id_primary = any(c[1] == "id" and c[2].upper() == "INTEGER" and c[5] == 1 for c in columns)
    return row[0] if id_primary and row and type(row[0]) is int else None


def write_auto_config(path: Path, values: dict[str, Any]) -> None:
    private_directory(path.parent)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            dir=path.parent,
            prefix=f".{path.stem}-",
            encoding="utf-8",
            delete=False,
        ) as output:
            temporary = Path(output.name)
            json.dump(values, output, ensure_ascii=False, indent=2)
            output.write("\n")
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


_log_cache: tuple[tuple[int, ...], float] | None = None


def _log_version(path: Path) -> tuple[int, ...]:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return ()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise OSError("diagnostic log must be an independent file")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _update_log(entry: bytes = b"", *, now: float) -> None:
    global _log_cache
    path = AUTO_DIR / "codex-auto.log"
    if not entry and not path.exists():
        return
    private_directory(AUTO_DIR)
    with path.with_suffix(".log.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        version = _log_version(path)
        cutoff = int(now) - _LOG_RETENTION
        if version and _log_cache and _log_cache[0] == version and _log_cache[1] >= cutoff:
            if entry:
                with path.open("ab") as output:
                    output.write(entry)
                _log_cache = _log_version(path), min(_log_cache[1], int(now))
            return
        try:
            lines = path.read_bytes().splitlines(keepends=True)
        except FileNotFoundError:
            lines = []
        earliest = int(now)
        retained = []
        for line in lines:
            try:
                stamp = time.mktime(time.strptime(line[:21].decode("ascii"), _LOG_TIME_FORMAT))
            except (ValueError, OverflowError):
                continue
            if stamp >= cutoff:
                retained.append(line)
                earliest = min(earliest, stamp)
        if len(retained) == len(lines):
            if entry:
                with path.open("ab") as output:
                    if lines and not lines[-1].endswith(b"\n"):
                        output.write(b"\n")
                    output.write(entry)
                _log_cache = _log_version(path), earliest
            return
        with tempfile.NamedTemporaryFile(
            dir=AUTO_DIR, prefix=".codex-auto-log-", delete=False
        ) as output:
            replacement = Path(output.name)
            try:
                output.writelines(retained)
                if entry and retained and not retained[-1].endswith(b"\n"):
                    output.write(b"\n")
                output.write(entry)
                output.close()
                replacement.replace(path)
                if entry:
                    _log_cache = _log_version(path), earliest
            finally:
                replacement.unlink(missing_ok=True)


def prune_auto_log() -> None:
    try:
        _update_log(now=time.time())
    except OSError:
        pass


def log_note(codex_home: Path, message: str) -> None:
    """Append diagnostic notes without writing over the TUI."""
    try:
        now = time.time()
        stamp = time.strftime(_LOG_TIME_FORMAT, time.localtime(now))
        message = " | ".join(message.splitlines())
        _update_log(f"{stamp} profile={codex_home} {message}\n".encode(), now=now)
    except OSError:
        pass
