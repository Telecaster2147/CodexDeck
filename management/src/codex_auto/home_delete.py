"""Inventory Home files without traversing links or removing unmanaged content."""

from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

LOCAL_FILES = frozenset({
    "auth.json", "config.toml", "models_cache.json", "version.json",
    ".codex-auto-install-scan.json", "session_index.jsonl",
})
DATABASE = re.compile(r"(?:state_[0-9]+|thread_history_[0-9]+|goals_1|logs_[0-9]+)"
                      r"\.sqlite(?:-wal|-shm|-journal)?")
SHARED_FOLDERS = ("sessions", "archived_sessions")


def file_version(info: os.stat_result) -> tuple[int, ...]:
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns)


@dataclass(frozen=True)
class HomeItem:
    name: str
    action: str
    count: int
    bytes: int
    version: tuple[int, ...]
    contents: tuple = ()


@dataclass(frozen=True)
class HomeInventory:
    path: Path
    identity: tuple[int, int]
    items: tuple[HomeItem, ...]

    @property
    def protected(self) -> tuple[HomeItem, ...]:
        return tuple(item for item in self.items if item.action == "keep")

    @property
    def stable_items(self) -> tuple[HomeItem, ...]:
        # An isolated SQLite read may create or remove the shared-memory sidecar.
        return tuple(item for item in self.items if not (
            item.action == "history" and item.name.endswith("-shm")
        ))

    def describe(self, *, english: bool = False, retire: bool = False, purge: bool = False) -> str:
        labels = (
            {"remove": "Remove", "keep": "Move out first", "shared": "Unlink", "history": "Preserve first"}
            if english else
            {"remove": "删除", "keep": "先移出 Home", "shared": "解除链接", "history": "先保护历史"}
        )
        if purge:
            labels["keep"] = "Permanently remove" if english else "彻底删除"
        lines = []
        for action, label in labels.items():
            items = [item for item in self.items if item.action == action]
            if items:
                if retire:
                    label = "Archive" if english else "归档"
                count = sum(item.count for item in items)
                size = sum(item.bytes for item in items)
                lines.append(f"{label} · {count} / {size} B")
                if action == "keep" or retire:
                    lines.extend(f"  {item.name!r} · {item.count} / {item.bytes} B" for item in items)
        return "\n".join(lines)


def _mount(fd):
    with open(f"/proc/self/fdinfo/{fd}") as stream:
        for line in stream:
            if line.startswith("mnt_id:"):
                return int(line.split()[1])
    raise ValueError("无法核实挂载点")


def _open(parent, name):
    directory = os.open(name, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY, dir_fd=parent)
    try:
        if _mount(directory) != _mount(parent):
            raise ValueError(f"拒绝进入挂载点：{name}")
        return directory
    except BaseException:
        os.close(directory)
        raise


def _tree(parent, name, expected):
    fd = _open(parent, name)
    try:
        if file_version(os.fstat(fd)) != expected:
            raise ValueError("目录身份变化，请重新预览")
        children = []
        count = size = 0
        for child in sorted(os.listdir(fd)):
            info = os.stat(child, dir_fd=fd, follow_symlinks=False)
            version = file_version(info)
            nested = ()
            if stat.S_ISDIR(info.st_mode):
                n, length, nested = _tree(fd, child, version)
                count += n
                size += length
            else:
                count += 1
                size += info.st_size
            children.append((child, version, nested))
        return count, size, tuple(children)
    finally:
        os.close(fd)


def _remove(parent, name, version, contents, removed):
    info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    current = file_version(info)
    # Another approved name for this inode may already have been unlinked.
    key = version[:2]
    if key in removed and current[:3] == version[:3] and current[4:6] == version[4:6] and (
        current[3] == version[3] - removed[key]
    ):
        version = current
    if current != version:
        raise ValueError(f"文件变化，请重新预览：{name!r}")
    if not stat.S_ISDIR(info.st_mode):
        os.unlink(name, dir_fd=parent)
        removed[key] = removed.get(key, 0) + 1
        return
    fd = _open(parent, name)
    try:
        if not os.path.samestat(os.fstat(fd), info) or set(os.listdir(fd)) != {c[0] for c in contents}:
            raise ValueError("目录内容变化，请重新预览")
        for child in contents:
            _remove(fd, *child, removed)
        if not os.path.samestat(info, os.stat(name, dir_fd=parent, follow_symlinks=False)):
            raise ValueError("目录身份变化，请重新预览")
        os.rmdir(name, dir_fd=parent)
    finally:
        os.close(fd)


def _classify(path: Path, info: os.stat_result, primary: Path, guidance: bytes) -> str:
    if path.name in SHARED_FOLDERS:
        if stat.S_ISLNK(info.st_mode) and path.resolve() == primary / path.name:
            return "shared"
        if stat.S_ISDIR(info.st_mode) and not any(path.iterdir()):
            return "remove"
    if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
        if DATABASE.fullmatch(path.name):
            return "history"
        if path.name in LOCAL_FILES or (
            path.name == "AGENTS.md" and info.st_size == len(guidance) and path.read_bytes() == guidance
        ):
            return "remove"
    return "keep"


def inventory(path: Path, primary: Path, guidance: bytes) -> HomeInventory:
    folder = path.lstat()
    if not stat.S_ISDIR(folder.st_mode):
        raise ValueError(f"Home 目录已变化：{path}")
    items = []
    names = sorted(path.iterdir())
    multiple_history = sum(p.match("thread_history_*.sqlite") for p in names) > 1
    for entry in names:
        info = entry.lstat()
        action = _classify(entry, info, primary, guidance)
        if multiple_history and entry.name.startswith("thread_history_"):
            action = "keep"
        count, size, contents = 1, info.st_size, ()
        if stat.S_ISDIR(info.st_mode):
            fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
            try:
                count, size, contents = _tree(fd, entry.name, file_version(info))
            finally:
                os.close(fd)
        items.append(HomeItem(entry.name, action, count, size, file_version(info), contents))
    return HomeInventory(path, (folder.st_dev, folder.st_ino), tuple(items))


def remove_local_items(plan: HomeInventory, *, purge=False) -> None:
    """Remove individually verified entries. Only descend into explicitly approved directory inventories."""
    if plan.protected and not purge:
        raise ValueError(plan.describe())
    parent = os.open(plan.path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = _open(parent, plan.path.name)
    finally:
        os.close(parent)
    try:
        info = os.fstat(fd)
        if (info.st_dev, info.st_ino) != plan.identity:
            raise ValueError("Home 目录已变化，请重新预览")
        if set(os.listdir(fd)) != {item.name for item in plan.items}:
            raise ValueError("Home 文件已变化，请重新预览")
        for item in plan.items:
            info = os.stat(item.name, dir_fd=fd, follow_symlinks=False)
            if file_version(info) != item.version:
                raise ValueError(f"Home 文件已变化，请重新预览：{item.name!r}")
        removed = {}
        for item in plan.items:
            _remove(fd, item.name, item.version, item.contents, removed)
        if not os.path.samestat(os.fstat(fd), plan.path.lstat()):
            raise ValueError("Home 目录已变化，请重新预览")
        plan.path.rmdir()
    finally:
        os.close(fd)
