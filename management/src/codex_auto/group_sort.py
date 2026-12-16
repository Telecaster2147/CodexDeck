"""Stable, one-shot ordering of a rotation draft from the local quota snapshot."""

from pathlib import Path

from .quota_view import read_quota

SORT_MODES = {
    "w+": ("week", False, "周剩余 ↑", "Week ↑"),
    "h+": ("short", False, "5h 剩余 ↑", "5h ↑"),
    "r+": ("week_reset", False, "周刷新 近", "Reset soon"),
    "w-": ("week", True, "周剩余 ↓", "Week ↓"),
    "h-": ("short", True, "5h 剩余 ↓", "5h ↓"),
    "r-": ("week_reset", True, "周刷新 远", "Reset late"),
}


def sort_members(directory: Path, members: list[str], mode: str) -> tuple[list[str], int]:
    field, descending, _, _ = SORT_MODES[mode]
    # Read fresh revisions without replacing the editor's original conflict baseline.
    rows = read_quota(directory=directory, group="").rows
    values = {
        row.name: getattr(row, field)
        for row in rows if field != "week_reset" or row.week is not None
    }
    known = [name for name in members if values.get(name) is not None]
    missing = [name for name in members if values.get(name) is None]
    return sorted(known, key=values.__getitem__, reverse=descending) + missing, len(missing)
