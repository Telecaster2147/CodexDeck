"""Best-effort shared index refreshes for managed interactive clients."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from uuid import UUID

from . import sync_settings
from .constants import auto_directory
from .storage import log_note

_ERRORS = (OSError, ValueError, RuntimeError, sqlite3.Error, TypeError, KeyError)


def status(*, directory=None):
    path = (directory or auto_directory()) / "session-sync.json"
    try:
        data = json.loads(path.read_bytes())
        return {"updated_at": float(data["updated_at"]), "pending": int(data["pending"]),
                "conflicts": int(data["conflicts"])}
    except _ERRORS:
        return {"updated_at": 0.0, "pending": 0, "conflicts": 0}


def _sync(home, ids=None, *, broadcast=False, force=False):
    if not force and not sync_settings.enabled(auto_directory()):
        return True
    if not home.is_dir():
        return True
    from codexdeck_management.session.live_refresh import synchronize

    pending, conflicts = synchronize(home, ids, broadcast=broadcast, force=force)
    return not pending and not conflicts


def refresh(home: Path, *, thread_id: str | None = None, force=False) -> bool:
    """Pull changes before listing or resuming. Failures never replace native replies."""
    try:
        return _sync(home, {str(UUID(thread_id))} if thread_id else None, force=force)
    except _ERRORS as exc:
        _failed(home, exc)
        return False


def _failed(home, exc):
    try:
        log_note(home, f"会话索引同步延后 · {type(exc).__name__}")
    except _ERRORS:
        pass


_lock = threading.Lock()
_jobs: dict[tuple[Path, tuple[str, str] | None, int], set[str]] = {}
_worker: threading.Thread | None = None


def _queue(home, *ids, source=None, attempt=0):
    global _worker
    with _lock:
        _jobs.setdefault((home, source, attempt), set()).update(ids)
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_drain, name="session-sync", daemon=False)
            _worker.start()


def request(home: Path) -> None:
    """Prepare the next default Home after releasing settings locks."""
    _queue(home, "")


def notify(home: Path, thread_id: str) -> None:
    """Only enqueue stable identifiers here. The caller can hold a transport lock."""
    try:
        tid = str(UUID(thread_id))
    except (ValueError, AttributeError, TypeError):
        return
    _queue(home, tid)


def deletion_scope(home: Path, thread_id: str):
    try:
        from codexdeck_management.session.live_deleted import previous_mark

        if key := visibility_key(home):
            return key, previous_mark(home, str(UUID(thread_id)))
    except (*_ERRORS, AttributeError):
        pass
    return None


def deleted(home: Path, thread_id: str, *, requested=None) -> None:
    try:
        from codexdeck_management.session.live_deleted import source_key

        tid = str(UUID(thread_id))
        if sync_settings.enabled(auto_directory()) and (source := source_key(home)):
            if requested is None or source == requested[0]:
                _queue(home, tid, source=requested or (source, ""))
    except (*_ERRORS, AttributeError):
        return


def visibility_key(home: Path):
    try:
        from codexdeck_management.session.live_deleted import source_key

        if sync_settings.enabled(auto_directory()):
            return source_key(home)
    except _ERRORS:
        pass
    return None


def hidden(home: Path, ids=None, *, expected=None) -> set[str]:
    try:
        if sync_settings.enabled(auto_directory()):
            from codexdeck_management.session.live_deleted import hidden as removed

            if not expected or visibility_key(home) == expected:
                result = removed(home, ids)
                if not expected or visibility_key(home) == expected:
                    return result
    except _ERRORS as exc:
        _failed(home, exc)
    return set()


def _confirm_deletions(home, ids, source, attempt):
    try:
        from codexdeck_management.session.live_deleted import confirm

        if not sync_settings.enabled(auto_directory()):
            return
        ids = confirm(home, ids, *source)
    except _ERRORS as exc:
        if attempt >= 5:
            _failed(home, exc)
            return
    if ids:
        if attempt < 5:
            # Give other Homes a turn. Never sleep while holding a maintenance lock.
            _queue(home, *ids, source=source, attempt=attempt + 1)
        else:
            try:
                log_note(home, "原生删除未确认，保留会话列表记录")
            except _ERRORS:
                pass


def _drain():
    global _worker
    while True:
        time.sleep(.12)
        with _lock:
            if not _jobs:
                _worker = None
                return
            key = next(iter(_jobs))
            home, source, attempt = key
            ids = _jobs.pop(key)
        if source:
            _confirm_deletions(home, ids, source, attempt)
            continue
        if "" in ids:
            refresh(home)
            ids.remove("")
        if not ids:
            continue
        # Native notifications can precede the rollout or SQLite commit.
        for delay in (0, .35, 1.0):
            if delay:
                time.sleep(delay)
            try:
                if _sync(home, ids, broadcast=True):
                    break
            except _ERRORS as exc:
                _failed(home, exc)
