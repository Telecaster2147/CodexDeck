"""Coordinate short settings edits, read-only work and quota checks across dashboards."""

from __future__ import annotations

import fcntl
import json
import os
import threading
import time
from collections.abc import Callable
from contextlib import ExitStack, contextmanager
from typing import Any

from codex_auto.constants import AUTO_DIR
from codex_auto.storage import write_auto_config


def running(app) -> tuple[Task, ...]:
    primary = getattr(app, "deck_task", None)
    return ((primary,) if primary is not None else ()) + getattr(app, "_deck_others", ())


def current(widget):
    return next((task for task in running(widget.app)
                 if getattr(task, "widget", widget) is widget), None)


def busy(widget, *, lane: str = "exclusive") -> bool:
    active = running(widget.app)
    if not active:
        return False
    if lane == "exclusive" or any(getattr(t, "lane", "exclusive") == "exclusive" for t in active):
        return True
    if lane == "read":
        return any(t.widget is widget for t in active) or sum(t.lane == "read" for t in active) >= 2
    return any(t.lane == lane for t in active)


def _publish(app, active) -> None:
    # Only the UI thread updates the registry. Keep the legacy primary handle
    # stable during a quota operation even if settings finish first.
    ordered = sorted(active, key=lambda task: task.lane != "quota")
    app.deck_task = ordered[0] if ordered else None
    app._deck_others = tuple(ordered[1:])


class Task:
    def __init__(self, widget, title: str, cancellable: bool, lane: str = "exclusive"):
        self.widget = widget
        self.lane = lane
        self.app = widget.app
        self.title = title
        self.cancellable = cancellable
        self.stop = threading.Event()
        self.message = ""
        self.started = time.monotonic()
        self.notice_until = 0.0

    def checkpoint(self):
        if self.stop.is_set():
            raise InterruptedError("已取消，已提交的操作保留")

    def post(self, callback, *args):
        self.app.call_later(callback, *args)

    def progress(self, text: str):
        self.message = str(text)


@contextmanager
def _lock(name, mode=fcntl.LOCK_EX, *, wait=False):
    AUTO_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(AUTO_DIR / name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as handle:
        fcntl.flock(handle, mode if wait else mode | fcntl.LOCK_NB)
        yield


@contextmanager
def task_lock(lane: str = "exclusive"):
    # Old dashboards also take this file exclusively. Only explicitly
    # classified work may share it. Writes still exclude every other lane.
    if lane not in {"exclusive", "read", "config", "quota"}:
        raise ValueError("Unknown management lane")

    with ExitStack() as stack:
        try:
            stack.enter_context(_lock("deck-task.lock", fcntl.LOCK_EX if lane == "exclusive"
                                      else fcntl.LOCK_SH))
            if lane == "read":
                try:
                    stack.enter_context(_lock("deck-read-1.lock"))
                except BlockingIOError:
                    stack.enter_context(_lock("deck-read-2.lock"))
            elif lane != "exclusive":
                stack.enter_context(_lock(f"deck-{lane}.lock"))
        except BlockingIOError:
            raise RuntimeError("其他面板正在操作，请稍后重试") from None
        yield


def _audit(task: Task, result: str) -> None:
    # The shared task lock no longer serializes this read-modify-write.
    with _lock("deck-audit.lock", wait=True):
        _append_audit(task, result)


def _append_audit(task: Task, result: str) -> None:
    path = AUTO_DIR / "deck-tasks.json"
    now = int(time.time())
    try:
        raw = json.loads(path.read_text())
        items = raw.get("events", []) if isinstance(raw, dict) else []
    except (OSError, ValueError):
        items = []
    if not isinstance(items, list):
        items = []
    keep = [
        item for item in items if isinstance(item, dict)
        and type(item.get("at")) is int and now - 259200 < item["at"] <= now
    ]
    category = next((s for s in (
        "额度", "轮换组", "Home", "清理", "同步", "压缩", "修复", "删除", "对齐", "维护",
    ) if s in task.title), "操作")
    keep.append({"at": now, "kind": category, "result": result,
                 "seconds": round(time.monotonic() - task.started, 2)})
    write_auto_config(path, {"events": keep[-500:]})


def notify_busy(widget) -> None:
    app = widget.app
    show = getattr(app, "show_task_busy", None)
    if show is not None:
        show()
    else:
        app.notify("已有管理任务正在进行", severity="warning")


def submit(widget, title: str, work: Callable[[Task], object], done: Callable[[Any], None],
           *, cancellable: bool = False, failed: Callable[[str], None] | None = None,
           lane: str = "exclusive") -> bool:
    app = widget.app
    if getattr(app, "_quit_when_ready", False):
        return False
    if busy(widget, lane=lane):
        notify_busy(widget)
        return False
    task = Task(widget, title, cancellable, lane)
    _publish(app, (*running(app), task))

    def finish(result, error):
        _publish(app, (t for t in running(app) if t is not task))
        if getattr(app, "_quit_when_ready", False):
            return
        if error is None:
            done(result)
        elif failed:
            failed(error)
        else:
            app.notify(error, title="任务未完成", severity="error")

    def run():
        result = error = None
        try:
            with task_lock(lane):
                try:
                    task.checkpoint()
                    result = work(task)
                except Exception as exc:
                    error = str(exc) or type(exc).__name__
                try:
                    _audit(task, "取消" if task.stop.is_set() else "异常" if error else "返回")
                except OSError:
                    task.post(app.notify, "管理摘要未保存")
        except Exception as exc:
            error = str(exc) or type(exc).__name__
        task.post(finish, result, error)

    # Keep writes alive until their safe completion even if the terminal disappears.
    try:
        threading.Thread(target=run, name=f"deck-{lane}", daemon=False).start()
    except RuntimeError:
        _publish(app, (t for t in running(app) if t is not task))
        raise
    return True
