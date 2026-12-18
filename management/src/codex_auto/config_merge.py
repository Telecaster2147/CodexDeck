"""Field-level three-way merge. State contains hashes, never prompt text."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

from .config_fields import category


def digest(value: Any) -> str:
    packed = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(packed.encode()).hexdigest()


EMPTY = digest(None)


@dataclass
class Merge:
    changes: dict[str, dict[str, Any]] = field(default_factory=dict, repr=False)
    sources: dict[str, str] = field(default_factory=dict)
    conflicts: dict[str, tuple[str, ...]] = field(default_factory=dict)
    deletions: dict[str, tuple[str, ...]] = field(default_factory=dict)
    baseline: dict = field(default_factory=dict, repr=False)


def merge(
    values: dict[str, dict], identities: dict[str, str], missing: set[str],
    previous: dict, groups: tuple[str, ...], resolutions: dict[str, str],
) -> Merge:
    result = Merge(baseline=previous.copy())
    unused = set(resolutions)
    keys = {key for home in values.values() for key in home}
    keys.update(key for key in previous if category(key) in groups)
    for key in sorted(keys):
        old = previous.get(key, {})
        known = old.get("homes", {})
        base = old.get("hash", EMPTY)
        current = {name: digest(data[key]) if key in data else EMPTY for name, data in values.items()}
        candidates = []
        unchanged = []
        deleted = []
        for name, value in current.items():
            tracked = known.get(name) == identities[name] and name not in missing
            if value == base:
                unchanged.append(name)
            elif value == EMPTY:
                # Losing a whole file or encountering a new Home is not a field deletion.
                if tracked:
                    candidates.append(name)
                    deleted.append(name)
            elif not tracked and value == old.get("removed"):
                # A newly imported copy cannot silently resurrect a deleted value.
                continue
            else:
                candidates.append(name)

        if len({current[n] for n in candidates}) > 1:
            if key not in resolutions:
                result.conflicts[key] = tuple(candidates)
                result.deletions[key] = tuple(deleted)
                continue
            source = resolutions[key]
            if source not in candidates:
                raise ValueError("配置冲突来源已变化，请重新预览")
            unused.discard(key)
        elif candidates:
            source = candidates[0]
        elif unchanged:
            source = unchanged[0]
        elif base == EMPTY:
            source = None
        else:
            # No surviving copy of the last known value. Never infer a deletion.
            continue

        target = values[source].get(key) if source else None
        desired = digest(target)
        if source:
            result.sources[key] = source
        for name, value in current.items():
            if value != desired:
                result.changes.setdefault(name, {})[key] = target
        record = {"hash": desired, "homes": identities}
        if desired == EMPTY:
            record["removed"] = base if base != EMPTY else old.get("removed")
        result.baseline[key] = record
    if unused:
        raise ValueError("指定字段已无冲突或不在同步范围，请重新预览")
    return result
