"""Observe native session changes and scope the managed resume picker."""

from __future__ import annotations

import sqlite3
import stat
from contextlib import suppress
from pathlib import Path
from threading import Condition

from . import session_sync

_CREATIONS = {"thread/start", "thread/fork"}
_MUTATIONS = {"thread/name/set", "thread/archive", "thread/unarchive", "thread/delete"}
_NOTIFICATIONS = {
    "thread/name/updated", "thread/archived", "thread/unarchived", "thread/deleted",
    "turn/completed",
}
_SYNC_ERRORS = (OSError, sqlite3.Error, ValueError, RuntimeError)


def _object(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _thread_id(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _shared_root(home: Path, params: dict) -> tuple[Path, str] | None:
    kinds = params.get("sourceKinds")
    if (params.get("currentAccountOnly") is not True or not isinstance(kinds, list)
            or not kinds or any(kind not in ("cli", "vscode") for kind in kinds)
            or (params.get("archived") is not None and type(params["archived"]) is not bool)):
        return None
    return _library_root(home, bool(params.get("archived")))


def _library_root(home: Path, archived: bool) -> tuple[Path, str] | None:
    from codexdeck_management.session.catalog import library_key
    from codexdeck_management.session.live_catalog import shared_homes

    if not (key := session_sync.visibility_key(home)) or not shared_homes(home):
        return None
    return library_key(home)[int(archived)], key


def _shared_row(row: dict, root: Path) -> bool:
    from codexdeck_management.session.rollouts import read_rollout_header

    raw = row.get("path")
    if not isinstance(raw, str) or not Path(raw).is_absolute():
        return False
    with suppress(*_SYNC_ERRORS):
        path = Path(raw)
        if path.is_symlink():
            return False
        path = path.resolve(strict=True)
        if not path.is_relative_to(root) or not path.name.startswith("rollout-") or path.suffix != ".jsonl":
            return False
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            return False
        header = read_rollout_header(path)
        return bool(header.session_meta and header.thread_id and header.thread_id == row.get("id"))
    return False


class SessionLifecycle:
    def __init__(self, home: Path):
        self.home = home
        self._ready = Condition()
        self._deletes: dict[int | str, tuple[str, str] | None] = {}
        self._lists: dict[int | str, str] = {}
        self._roots: dict[int | str, tuple[tuple[Path, str], bool]] = {}
        self._pending: dict[int | str, tuple[str, str | None]] = {}

    def prepare_list(self, message: dict) -> bool:
        """Keep cursors and every native filter except the account restriction."""
        if message.get("method") != "thread/list" or type(message.get("id")) not in (int, str):
            return False
        params = _object(message.get("params"))
        with suppress(*_SYNC_ERRORS):
            root = _shared_root(self.home, params)
            if root is not None:
                with self._ready:
                    self._roots[message["id"]] = root, bool(params.get("archived"))
                params["currentAccountOnly"] = False
                return True
        return False

    def before_request(self, message: dict) -> None:
        request_id = message.get("id")
        if message.get("method") == "thread/delete" and type(request_id) in (int, str):
            thread = _thread_id(_object(message.get("params")).get("threadId"))
            if thread:
                scope = session_sync.deletion_scope(self.home, thread)
                with self._ready:
                    self._deletes[request_id] = scope
        if message.get("method") != "thread/list":
            return
        if type(request_id) in (int, str) and (key := session_sync.visibility_key(self.home)):
            with self._ready:
                self._lists[request_id] = key
        if _object(message.get("params")).get("cursor") is not None:
            return
        # Give already forwarded mutations time to settle before reading the
        # index. The reader remains free to receive and forward their replies.
        with self._ready:
            self._ready.wait_for(lambda: not self._pending, timeout=1)
        with suppress(*_SYNC_ERRORS):
            session_sync.refresh(self.home)

    def request(self, message: dict) -> None:
        method, request_id = message.get("method"), message.get("id")
        if not isinstance(method, str) or type(request_id) not in (int, str):
            return
        thread = _thread_id(_object(message.get("params")).get("threadId"))
        if method in _CREATIONS or (method in _MUTATIONS and thread):
            with self._ready:
                self._pending[request_id] = method, thread

    def filter_list(self, message: dict) -> bool:
        if type(message.get("id")) not in (int, str) or "method" in message:
            return False
        with self._ready:
            key = self._lists.pop(message["id"], None)
            scope = self._roots.pop(message["id"], None)
        result = _object(message.get("result"))
        rows = result.get("data")
        if not isinstance(rows, list) or (not key and scope is None):
            return False
        ids = {tid for row in rows if (tid := _thread_id(_object(row).get("id")))}
        hidden = session_sync.hidden(self.home, ids, expected=key) if key and ids else set()
        root = None
        if scope:
            expected, archived = scope
            with suppress(*_SYNC_ERRORS):
                if _library_root(self.home, archived) == expected:
                    root = expected[0]
            if root is None:
                result["data"] = []
                return True
        kept = [row for row in rows if _thread_id(_object(row).get("id")) not in hidden
                and (root is None or _shared_row(_object(row), root))]
        if len(kept) == len(rows):
            return False
        result["data"] = kept
        return True

    def receive(self, message: dict) -> None:
        method, request_id = message.get("method"), message.get("id")
        if "id" not in message and isinstance(method, str):
            params = _object(message.get("params"))
            if method == "thread/started":
                self._notify(_thread_id(_object(params.get("thread")).get("id")))
            elif method in _NOTIFICATIONS:
                self._notify(_thread_id(params.get("threadId")), method == "thread/deleted")
            return
        if "method" in message or type(request_id) not in (int, str):
            return
        if "error" not in message and "result" not in message:
            return
        with self._ready:
            pending = self._pending.pop(request_id, None)
            if pending is None:
                return
            method, thread = pending
            bound = request_id in self._deletes
            requested = self._deletes.pop(request_id, None)
            result = message.get("result")
            if "error" not in message and isinstance(result, dict):
                if method in _CREATIONS:
                    thread = _thread_id(_object(result.get("thread")).get("id"))
                if method != "thread/delete":
                    self._notify(thread)
                elif not result or (result.keys() == {"deleted"} and result["deleted"] is True):
                    if not bound:
                        self._notify(thread, deleted=True)
                    elif requested and thread:
                        session_sync.deleted(self.home, thread, requested=requested)
            self._ready.notify_all()

    def close(self) -> None:
        with self._ready:
            self._pending.clear()
            self._deletes.clear()
            self._lists.clear()
            self._roots.clear()
            self._ready.notify_all()

    def _notify(self, thread: str | None, deleted=False) -> None:
        if thread is not None:
            with suppress(*_SYNC_ERRORS):
                callback = session_sync.deleted if deleted else session_sync.notify
                callback(self.home, thread)
