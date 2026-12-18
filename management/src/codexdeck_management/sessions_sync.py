"""Shared tree linking and per-Home synchronization."""

from __future__ import annotations

import filecmp
import os
import shutil
import stat as stat_mode
import tempfile
from pathlib import Path

from .sessions_scope import SHARED_SESSION_DIRS


def _session_tree(root: Path) -> list[Path]:
    if not root.exists():
        return []
    files = []

    def fail(error: OSError) -> None:
        raise error

    for directory, dirs, names in os.walk(root, onerror=fail, followlinks=False):
        for name in dirs + names:
            path = Path(directory) / name
            mode = path.lstat().st_mode
            if stat_mode.S_ISREG(mode):
                files.append(path.relative_to(root))
            elif not stat_mode.S_ISDIR(mode):
                raise ValueError(f"会话树包含链接或特殊文件：{path}")
    return files


def _sync_plan(source: Path, targets: list[Path]) -> list[tuple[Path, Path, list[Path]]]:
    plans = []
    seen: dict[Path, Path] = {}
    for name in SHARED_SESSION_DIRS:
        root = source / name
        if root.is_symlink() or (root.exists() and not root.is_dir()):
            raise ValueError(f"共享源须为实际目录：{root}")
        seen.update((root / rel, root / rel) for rel in _session_tree(root))
        for home in targets:
            entry = home / name
            if entry.is_symlink():
                if entry.resolve() != root:
                    raise ValueError(f"已有链接指向其他位置：{entry}")
                continue
            if entry.exists() and not entry.is_dir():
                raise ValueError(f"目标不是目录：{entry}")
            additions = []
            for rel in _session_tree(entry):
                dest = root / rel
                previous = seen.get(dest)
                if previous is not None:
                    if not filecmp.cmp(previous, entry / rel, shallow=False):
                        raise ValueError(f"会话文件内容冲突：{previous} 与 {entry / rel}")
                else:
                    seen[dest] = entry / rel
                    additions.append(rel)
            plans.append((entry, root, additions))
    # Existing source files already passed the tree walk. Only additions can
    # introduce a file/directory conflict. Check each ancestor once.
    checked = set()
    for dest, origin in seen.items():
        if dest == origin:
            continue
        for parent in dest.parents:
            if parent in checked:
                break
            if parent in seen or parent.is_file():
                raise ValueError(f"会话文件与目录冲突：{dest}")
            checked.add(parent)
        if dest.is_dir():
            raise ValueError(f"会话文件与目录冲突：{dest}")
    return plans


def _install_session_links(plans: list[tuple[Path, Path, list[Path]]]) -> list[Path]:
    backups = []
    for entry, root, additions in plans:
        root.mkdir(mode=0o700, exist_ok=True)
        for rel in additions:
            dest = root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=dest.parent, prefix=".sync-") as staged:
                shutil.copy2(entry / rel, staged.name)
                os.link(staged.name, dest)
        saved = None
        if entry.exists():
            backup = Path(tempfile.mkdtemp(prefix=".session-sync-backup-", dir=entry.parent))
            saved = backup / entry.name
            entry.rename(saved)
        try:
            entry.symlink_to(root, target_is_directory=True)
        except OSError:
            if saved is not None:
                saved.rename(entry)
            raise
        if saved is not None:
            if any(saved.iterdir()):
                backups.append(saved)
            else:
                saved.rmdir()
                saved.parent.rmdir()
    return backups
