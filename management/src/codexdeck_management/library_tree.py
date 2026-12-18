"""Library tree ordering, branches and compact row labels."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from .library_data import Entry


def _tree_branches(entries: list[Entry]) -> list[tuple[Entry, list[tuple[Entry, int]]]]:
    """Group subagent descendants under each main session root via DFS."""
    children: dict[str, list[Entry]] = defaultdict(list)
    for entry in entries:
        if entry.category == "subagent" and entry.record:
            for parent in entry.record.parent_ids:
                children[parent].append(entry)

    branches: list[tuple[Entry, list[tuple[Entry, int]]]] = []
    visited: set[str] = set()
    for root in (item for item in entries if item.category == "main"):
        if root.key in visited:
            continue
        descendants: list[tuple[Entry, int]] = []
        stack = [(root, 0)]
        while stack:
            entry, depth = stack.pop()
            if entry.key in visited:
                continue
            visited.add(entry.key)
            if depth > 0:
                descendants.append((entry, depth))
            stack.extend(
                (child, depth + 1)
                for child in reversed(children[entry.thread])
                if child.copies.keys() & entry.copies.keys()
            )
        branches.append((root, descendants))
    return branches


def _tree(entries: list[Entry]) -> list[tuple[Entry, int]]:
    result: list[tuple[Entry, int]] = []
    for root, descendants in _tree_branches(entries):
        result.append((root, 0))
        result.extend(descendants)
    return result


def _tree_prefixes(shown_desc: list[tuple[Entry, int]]) -> list[str]:
    """Compute per-parent tree connector prefixes with ancestor continuation bars."""
    prefixes: list[str] = []
    next_levels: list[int] = []
    siblings: set[int] = set()
    for _, depth in reversed(shown_desc):
        if depth <= 0:
            prefixes.append("")
        else:
            parts = ["│ " if level in siblings else "  " for level in range(1, depth)]
            parts.append("├─ " if depth in siblings else "└─ ")
            prefixes.append("".join(parts))
        while next_levels and next_levels[-1] > depth:
            siblings.remove(next_levels.pop())
        if depth not in siblings:
            next_levels.append(depth)
            siblings.add(depth)
    prefixes.reverse()
    return prefixes


def _unique_prefix(entry: Entry, entries: list[Entry], home: Path) -> str:
    others = {item.thread for item in entries if item.thread != entry.thread and home in item.copies}
    length = next(
        (
            count
            for count in range(8, len(entry.thread) + 1)
            if not any(other.startswith(entry.thread[:count]) for other in others)
        ),
        len(entry.thread),
    )
    return entry.thread[:length]
