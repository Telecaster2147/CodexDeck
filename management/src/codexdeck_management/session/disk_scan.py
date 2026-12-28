"""Count allocated bytes of distinct ordinary files in selected Homes."""

import os
import re
from pathlib import Path
from threading import Event

from .disk_walk import walk

_DATABASES = {"state": "state", "goals": "state", "logs": "logs", "thread_history": "history"}
_ROOTS = {
    "log": "logs",
    "logs": "logs",
    "packages": "installs",
    "generated_images": "images",
    "sessions": "sessions",
    "archived_sessions": "archives",
}


def _category(path: Path) -> str:
    if len(path.parts) == 1:
        if path.name == "session_index.jsonl":
            return "state"
        match = re.fullmatch(r"([a-z_]+)_[0-9]+\.sqlite(?:-wal|-shm|-journal)?", path.name)
        return _DATABASES.get(match[1], "other") if match else "other"
    if path.parts[:2] == (".tmp", "plugins"):
        return "plugin_tree"
    if path.parts[:2] == ("plugins", "cache"):
        return "plugins"
    return _ROOTS.get(path.parts[0], "other")


def scan(homes: list[Path], *, stop: Event | None = None) -> dict:
    """Charge hard links once, to the first category encountered across all Homes."""
    categories = dict.fromkeys(
        (
            "state",
            "logs",
            "history",
            "plugin_tree",
            "plugins",
            "installs",
            "images",
            "sessions",
            "archives",
            "other",
        ),
        0,
    )
    seen: set[tuple[int, int]] = set()

    def count(path: Path, info: os.stat_result) -> None:
        key = info.st_dev, info.st_ino
        if key not in seen:
            seen.add(key)
            categories[_category(path)] += info.st_blocks * 512

    warnings = walk(homes, count, stop)
    return {"bytes": sum(categories.values()), "categories": categories, "warnings": warnings}
