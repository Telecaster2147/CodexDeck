"""Retain a retired Home in a private location on its original filesystem."""

from __future__ import annotations

import os
from contextlib import ExitStack
from pathlib import Path


def archive_path(home: Path) -> Path:
    return home.parent / ".retired" / home.name / "home"


def _open_directory(stack: ExitStack, name: str | Path, *, parent: int | None = None) -> int:
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    stack.callback(os.close, fd)
    return fd


def archive_home(home: Path, identity: tuple[int, int]) -> Path:
    destination = archive_path(home)
    with ExitStack() as stack:
        managed = _open_directory(stack, home.parent)
        source = os.stat(home.name, dir_fd=managed, follow_symlinks=False)
        if (source.st_dev, source.st_ino) != identity or source.st_uid != os.getuid():
            raise ValueError("Home 目录身份或所有者已变化，请重新预览")
        try:
            os.mkdir(".retired", mode=0o700, dir_fd=managed)
        except FileExistsError:
            pass
        archive = _open_directory(stack, ".retired", parent=managed)
        info = os.fstat(archive)
        if info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_dev != source.st_dev:
            raise ValueError("归档目录须为当前用户的私有目录，且与 Home 位于同一文件系统")
        try:
            os.mkdir(home.name, mode=0o700, dir_fd=archive)
        except FileExistsError as error:
            raise ValueError(f"已有此 Home 的归档，请先处理现有归档：{destination.parent}") from error
        try:
            bucket = _open_directory(stack, home.name, parent=archive)
            current = os.stat(home.name, dir_fd=managed, follow_symlinks=False)
            if not os.path.samestat(source, current):
                raise OSError("Home 目录已变化，请重新预览")
            # No entry can exist in this freshly reserved private bucket.
            os.rename(home.name, "home", src_dir_fd=managed, dst_dir_fd=bucket)
        except OSError:
            os.rmdir(home.name, dir_fd=archive)
            raise
    return destination
