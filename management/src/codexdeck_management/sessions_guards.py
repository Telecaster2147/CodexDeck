"""Shared guard primitives for maintenance commands."""

from __future__ import annotations

import fcntl
import hashlib
import json
from contextlib import contextmanager
from pathlib import Path


class MaintenanceBusy(RuntimeError):
    """Global mutation or quota lock is held by another process."""


def digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def identity(path: Path, *, version: bool = True) -> tuple:
    try:
        info = path.stat()
    except FileNotFoundError:
        return str(path), str(path.resolve()), None
    base = (str(path), str(path.resolve()), info.st_dev, info.st_ino, info.st_mode)
    return (*base, info.st_size, info.st_mtime_ns) if version else base


def quota_lock_path() -> Path:
    from codex_auto.constants import AUTO_DIR
    return AUTO_DIR / "home-wake.lock"


@contextmanager
def quota_exclusion(*, preview: bool = False):
    path = quota_lock_path()
    if preview and not path.exists():
        yield
        return
    if not preview:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        handle = path.open("rb" if preview else "ab")
    except FileNotFoundError:
        if not preview:
            raise
        yield
        return
    with handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise MaintenanceBusy("另一个终端正在查询或唤醒额度，请稍后重新预览。") from exc
        yield
