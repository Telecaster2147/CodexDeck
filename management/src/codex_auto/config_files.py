"""Guarded file I/O for cross-Home configuration transactions."""

from __future__ import annotations

import os
import secrets
import stat
from contextlib import ExitStack
from pathlib import Path

from .home_delete import file_version

MAX_BYTES = 4 * 1024 * 1024
_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_CHANGED = "配置文件或目录已有变动，请重新预览"


def _open_parent(path: Path) -> int:
    if ".." in path.parts:
        raise ValueError("配置路径无效")
    absolute = path.absolute()
    fd = os.open(absolute.anchor, _DIRECTORY)
    try:
        for part in absolute.parts[1:]:
            child = os.open(part, _DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def _check_parent(path: Path, fd: int) -> None:
    current = _open_parent(path)
    try:
        if not os.path.samestat(os.fstat(fd), os.fstat(current)):
            raise ValueError(_CHANGED)
    finally:
        os.close(current)


def _safe_version(info: os.stat_result) -> tuple[int, ...]:
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid():
        raise ValueError("配置路径必须是当前用户拥有的独立普通文件")
    if info.st_size > MAX_BYTES:
        raise ValueError("配置文件超过 4 MiB")
    return file_version(info)


def _version(parent: int, name: str) -> tuple[int, ...] | None:
    try:
        return _safe_version(os.stat(name, dir_fd=parent, follow_symlinks=False))
    except FileNotFoundError:
        return None


def _read(parent: int, name: str) -> tuple[bytes | None, tuple[int, ...] | None]:
    try:
        fd = os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=parent)
    except FileNotFoundError:
        return None, None
    try:
        version = _safe_version(os.fstat(fd))
        # O_PATH lets us validate the inode before opening it for reading.
        with open(f"/proc/self/fd/{fd}", "rb") as stream:
            content = stream.read(MAX_BYTES + 1)
        if len(content) > MAX_BYTES or _version(parent, name) != version:
            raise ValueError(_CHANGED)
        return content, version
    finally:
        os.close(fd)


def read(path: Path) -> bytes | None:
    """Read one bounded, private file and return None for missing paths."""
    try:
        try:
            parent = _open_parent(path.parent)
        except FileNotFoundError:
            return None
        try:
            content, _ = _read(parent, path.name)
            _check_parent(path.parent, parent)
            return content
        finally:
            os.close(parent)
    except OSError:
        raise OSError("无法读取配置文件") from None


def _publish(path: Path, parent: int, expected: tuple[int, ...] | None,
             content: bytes, *, restoring: bool = False) -> tuple[int, ...]:
    name = ".config-sync-" + secrets.token_hex(16)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    with os.fdopen(os.open(name, flags, 0o600, dir_fd=parent), "wb") as stream:
        try:
            fd = stream.fileno()
            os.fchmod(fd, 0o600)
            stream.write(content)
            stream.flush()
            os.fsync(fd)
            staged = _safe_version(os.fstat(fd))
            if not restoring:
                _check_parent(path.parent, parent)
            if _version(parent, name) != staged or _version(parent, path.name) != expected:
                raise ValueError(_CHANGED)
            if expected is None:
                os.link(name, path.name, src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)
                os.unlink(name, dir_fd=parent)
            else:
                os.replace(name, path.name, src_dir_fd=parent, dst_dir_fd=parent)
            written = _safe_version(os.fstat(fd))
            if written[:-1] != staged[:-1]:
                raise ValueError(_CHANGED)
            return written
        finally:
            try:
                if os.path.samestat(os.fstat(stream.fileno()),
                                    os.stat(name, dir_fd=parent, follow_symlinks=False)):
                    os.unlink(name, dir_fd=parent)
            except FileNotFoundError:
                pass


def _commit(before: dict[Path, bytes | None], after: dict[Path, bytes]) -> None:
    if not after.keys() <= before.keys() or any(len(value) > MAX_BYTES for value in after.values()):
        raise ValueError("配置事务范围或写入大小无效")
    with ExitStack() as stack:
        parents: dict[Path, int] = {}
        versions = {}
        for path, expected in before.items():
            if path.parent not in parents:
                parent = parents[path.parent] = _open_parent(path.parent)
                stack.callback(os.close, parent)
            content, versions[path] = _read(parents[path.parent], path.name)
            if content != expected:
                raise ValueError(_CHANGED)

        def verify() -> None:
            for path, parent in parents.items():
                _check_parent(path, parent)
            for path, expected in versions.items():
                if _version(parents[path.parent], path.name) != expected:
                    raise ValueError(_CHANGED)

        verify()
        written = []
        try:
            for path, content in after.items():
                versions[path] = _publish(path, parents[path.parent], versions[path], content)
                written.append(path)
            verify()
        except BaseException:
            rollback_failed = False
            for path in reversed(written):
                parent, expected, original = parents[path.parent], versions[path], before[path]
                try:
                    if _version(parent, path.name) != expected:
                        raise ValueError(_CHANGED)
                    if original is None:
                        os.unlink(path.name, dir_fd=parent)
                    else:
                        _publish(path, parent, expected, original, restoring=True)
                except (OSError, ValueError):
                    rollback_failed = True
            if rollback_failed:
                raise ValueError("配置同步中断，部分文件无法安全恢复，请重新预览") from None
            raise


def commit(before: dict[Path, bytes | None], after: dict[Path, bytes]) -> None:
    """Compare all inputs, publish in insertion order, and roll back on failure."""
    try:
        _commit(before, after)
    except OSError:
        raise OSError("无法提交配置文件") from None
