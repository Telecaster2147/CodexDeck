"""Observe durable native session changes without altering the wire protocol."""

from __future__ import annotations

import sqlite3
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


class SessionLifecycle:
    def __init__(self, home: Path):
        self.home = home
        self._ready = Condition()
        self._lists: dict[int | str, set[str]] = {}
        self._hidden: set[str] = set()
        self._pending: dict[int | str, tuple[str, str | None]] = {}

    def before_request(self, message: dict) -> None:
        if message.get("method") != "thread/list":
            return
        if _object(message.get("params")).get("cursor") is not None:
            return
        # Give already forwarded mutations time to settle before reading the
        # index. The reader remains free to receive and forward their replies.
        with self._ready:
            self._ready.wait_for(lambda: not self._pending, timeout=1)
        with suppress(*_SYNC_ERRORS):
            session_sync.refresh(self.home)
            self._hidden = session_sync.hidden(self.home)

    def request(self, message: dict) -> None:
        method, request_id = message.get("method"), message.get("id")
        if not isinstance(method, str) or type(request_id) not in (int, str):
            return
        thread = _thread_id(_object(message.get("params")).get("threadId"))
        if method == "thread/list" and self._hidden:
            with self._ready:
                self._lists[request_id] = self._hidden
        if method in _CREATIONS or (method in _MUTATIONS and thread):
            with self._ready:
                self._pending[request_id] = method, thread

    def filter_list(self, message: dict) -> bool:
        if type(message.get("id")) not in (int, str) or "method" in message:
            return False
        with self._ready:
            hidden = self._lists.pop(message["id"], None)
        result = _object(message.get("result"))
        rows = result.get("data")
        if not hidden or not isinstance(rows, list):
            return False
        kept = [row for row in rows if _thread_id(_object(row).get("id")) not in hidden]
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
            result = message.get("result")
            if "error" not in message and isinstance(result, dict):
                if method in _CREATIONS:
                    thread = _thread_id(_object(result.get("thread")).get("id"))
                if method != "thread/delete" or result.get("deleted") is not False:
                    self._notify(thread, method == "thread/delete")
            self._ready.notify_all()

    def close(self) -> None:
        with self._ready:
            self._pending.clear()
            self._ready.notify_all()

    def _notify(self, thread: str | None, deleted=False) -> None:
        if thread is not None:
            with suppress(*_SYNC_ERRORS):
                callback = session_sync.deleted if deleted else session_sync.notify
                callback(self.home, thread)
