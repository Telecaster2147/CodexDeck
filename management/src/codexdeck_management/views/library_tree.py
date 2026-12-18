"""Library tree ordering, branches and compact row labels."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from rich.cells import cell_len

from ..library_data import Entry
from ..sessions import fmt_ts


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


def _truncate_cells(text: str, max_cells: int, *, middle: bool = False) -> str:
    if max_cells <= 0:
        return ""
    if cell_len(text) <= max_cells:
        return text
    if max_cells == 1:
        return "…"
    if not middle:
        out = []
        used = 0
        for ch in text:
            w = cell_len(ch)
            if used + w > max_cells - 1:
                break
            out.append(ch)
            used += w
        return "".join(out) + "…"
    # Middle truncation keeps the path basename visible when space is tight.
    budget = max_cells - 1
    head_budget = max(1, budget // 3)
    tail_budget = max(1, budget - head_budget)
    head = []
    used = 0
    for ch in text:
        w = cell_len(ch)
        if used + w > head_budget:
            break
        head.append(ch)
        used += w
    tail = []
    used = 0
    for ch in reversed(text):
        w = cell_len(ch)
        if used + w > tail_budget:
            break
        tail.append(ch)
        used += w
    return "".join(head) + "…" + "".join(reversed(tail))


def _compact_ts(ts: int) -> str:
    raw = fmt_ts(ts)
    return raw[5:16] if len(raw) >= 16 else raw


def _subagent_badge(count: int, expanded: bool, lang: str, *, compact: bool) -> str:
    prefix = "" if expanded else "+"
    if compact:
        return f"({prefix}{count})"
    if lang == "en":
        noun = "subagent" if count == 1 else "subagents"
        return f"({prefix}{count} {noun})"
    return f"({prefix}{count} 子代理)"
