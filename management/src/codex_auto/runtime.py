"""Private, per-operation directories for ephemeral Auto resources."""

from __future__ import annotations

import fcntl
import os
import stat
import tempfile
from collections.abc import Generator
from contextlib import contextmanager, suppress
from pathlib import Path

from codexdeck.xdg import absolute_env, cache_home, private_directory

from .storage import log_note


def runtime_root() -> Path | None:
    path = absolute_env("XDG_RUNTIME_DIR")
    if path is None:
        return None
    try:
        info = path.lstat()
    except OSError:
        return None
    if (info.st_uid == os.getuid() and stat.S_ISDIR(info.st_mode)
            and stat.S_IMODE(info.st_mode) == 0o700):
        return path
    return None


_MARKER = ".codex-auto-runtime-v1"


def _private(path: Path) -> bool:
    info = path.lstat()
    return (stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == 0o700)


def _reclaim(path: Path) -> bool:
    """Remove only abandoned, marked resources. Never recurse through a stale directory."""
    if not _private(path) or not os.path.lexists(path / _MARKER):
        return False
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        if not os.path.samestat(path.lstat(), os.fstat(fd)):
            return False
        entries = set(os.listdir(fd))
        if entries not in ({_MARKER}, {_MARKER, "tui.sock"}):
            return False
        marker = os.stat(_MARKER, dir_fd=fd, follow_symlinks=False)
        if (not stat.S_ISREG(marker.st_mode) or marker.st_size
                or marker.st_uid != os.geteuid() or marker.st_nlink != 1
                or stat.S_IMODE(marker.st_mode) != 0o600):
            return False
        if "tui.sock" in entries:
            node = os.stat("tui.sock", dir_fd=fd, follow_symlinks=False)
            if (not path.name.startswith(".ca-") or not stat.S_ISSOCK(node.st_mode)
                    or node.st_uid != os.geteuid()):
                return False
            os.unlink("tui.sock", dir_fd=fd)
        os.unlink(_MARKER, dir_fd=fd)
        if not os.path.samestat(path.lstat(), os.fstat(fd)):
            return False
        path.rmdir()
        return True
    finally:
        os.close(fd)


def _sweep(root: Path, home: Path) -> None:
    if not _private(root):
        raise PermissionError(f"Auto 运行目录权限或归属无效：{root}")
    unknown = 0
    for item in root.iterdir():
        if not item.name.startswith((".ca-", "wake-")):
            continue
        try:
            unknown += not _reclaim(item)
        except FileNotFoundError:
            continue
        except OSError:
            unknown += 1
    if unknown:
        log_note(home, f"警告 · {root} 保留 {unknown} 个无法验证归属或内容的临时对象")


def _allocate(root: Path, prefix: str, home: Path) -> tempfile.TemporaryDirectory:
    private_directory(root)
    _sweep(root, home)
    return tempfile.TemporaryDirectory(prefix=prefix, dir=root)


@contextmanager
def temporary_runtime(prefix: str, home: Path) -> Generator[str, None, None]:
    root = runtime_root()
    directory = None
    fallback = cache_home() / "codex-auto/runtime"
    if root is not None:
        primary = root / "codex-auto"
        with suppress(OSError):
            directory = _allocate(primary, prefix, home)
        if directory is not None and fallback != primary:
            try:
                _sweep(fallback, home)
            except FileNotFoundError:
                pass
            except OSError:
                log_note(home, f"警告 · 无法检查备用运行目录：{fallback}")
    if directory is None:
        log_note(home, "警告 · XDG_RUNTIME_DIR 不可用，临时目录回退到用户缓存")
        directory = _allocate(fallback, prefix, home)
    with directory as name:
        fd = os.open(name, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            marker = Path(name) / _MARKER
            marker.touch(mode=0o600, exist_ok=False)
            try:
                yield name
            finally:
                marker.unlink(missing_ok=True)
        finally:
            os.close(fd)
