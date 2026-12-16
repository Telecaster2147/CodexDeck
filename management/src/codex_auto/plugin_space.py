"""Files that Codex and Git publish by replacement, eligible for deduplication."""

from __future__ import annotations

import os
import re
import stat
from collections.abc import Iterator
from pathlib import Path

REMOTE_CACHE = Path("plugins/cache/openai-curated-remote")
GIT_PACKS = Path(".tmp/plugins/.git/objects/pack")
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+][A-Za-z0-9_.+-]+)?")
PACK = re.compile(r"pack-(?:[a-f0-9]{40}|[a-f0-9]{64})\.(?:pack|idx|rev)")
STATIC_SUFFIXES = frozenset({".gif", ".jpeg", ".jpg", ".md", ".png", ".svg", ".webp"})
TEMPLATE_SUFFIXES = frozenset({".docx", ".pdf", ".pptx", ".xlsx"})


def _children(directory: Path) -> Iterator[Path]:
    # An install can move the directory while the scanner is enumerating it.
    try:
        yield from directory.iterdir()
    except (FileNotFoundError, NotADirectoryError):
        pass


def _mode(path: Path) -> int:
    try:
        return path.lstat().st_mode
    except (FileNotFoundError, NotADirectoryError):
        return 0


def _local_root(path: Path) -> bool:
    return stat.S_ISDIR(_mode(path)) and path.resolve() == path


def _walk_error(error: OSError) -> None:
    if not isinstance(error, (FileNotFoundError, NotADirectoryError)):
        raise error


def _assets(root: Path) -> Iterator[Path]:
    if not stat.S_ISDIR(_mode(root)):
        return
    for directory, subdirs, filenames in os.walk(root, onerror=_walk_error):
        subdirs[:] = [name for name in subdirs if not name.startswith(".")]
        parent = Path(directory)
        suffixes = STATIC_SUFFIXES
        if root.name == "assets" or "assets" in parent.relative_to(root).parts:
            suffixes = suffixes | TEMPLATE_SUFFIXES
        for name in filenames:
            path = parent / name
            if name.startswith(".") or path.suffix.lower() not in suffixes:
                continue
            mode = _mode(path)
            if stat.S_ISREG(mode) and not mode & 0o111:
                yield path


def extra_files(home: Path) -> Iterator[Path]:
    """Yield local, Home-relative plugin assets and read-only Git pack files."""
    cache = home / REMOTE_CACHE
    if _local_root(cache):
        for plugin in _children(cache):
            if plugin.name.startswith(".") or not stat.S_ISDIR(_mode(plugin)):
                continue
            for version in _children(plugin):
                if VERSION.fullmatch(version.name) and stat.S_ISDIR(_mode(version)):
                    # Codex stages the bundle before activating its version directory.
                    for part in ("assets", "skills"):
                        for path in _assets(version / part):
                            yield path.relative_to(home)

    packs = home / GIT_PACKS
    if _local_root(packs):
        for path in _children(packs):
            if not PACK.fullmatch(path.name):
                continue
            mode = _mode(path)
            if stat.S_ISREG(mode) and not mode & 0o222:
                yield path.relative_to(home)
