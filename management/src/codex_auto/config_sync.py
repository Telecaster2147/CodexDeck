"""Opt-in cross-Home preference sync. Never persist a copy of a Home's configuration."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from codexdeck.xdg import private_directory

from .config_fields import DEFAULT_GROUPS, GROUPS, extract, render
from .config_files import commit, read
from .config_merge import merge
from .config_model_capabilities import validate_persistent
from .constants import config_directory
from .homes import DEFAULT_HOME, home_path, list_homes

_CONFIG = "config-sync.json"
_STATE = "config-sync-baseline.json"


def _groups(groups):
    if not isinstance(groups, (list, tuple)) or not groups or any(k not in GROUPS for k in groups):
        raise ValueError("请选择有效的配置类别")
    return tuple(dict.fromkeys(groups))


def _decode(data: bytes) -> dict:
    try:
        obj = json.loads(data)
        if isinstance(obj, dict) and obj.get("version") == 1:
            return obj
    except (ValueError, RecursionError):
        pass
    raise ValueError("配置同步记录无效")


def _encode(**values) -> bytes:
    return (json.dumps(dict(version=1, **values), sort_keys=True) + "\n").encode()


@contextmanager
def _lock(directory):
    if directory.is_symlink():
        raise ValueError("配置同步目录不能是链接")
    path = private_directory(directory) / "config-sync.lock"
    with os.fdopen(os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600), "rb") as f:
        if os.fstat(f.fileno()).st_nlink != 1 or not path.is_file():
            raise ValueError("配置同步锁无效")
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def preferences(directory: Path) -> tuple[bool, tuple[str, ...]]:
    raw = read(config_directory(directory) / _CONFIG)
    if raw is None:
        return False, tuple(DEFAULT_GROUPS)
    obj = _decode(raw)
    if type(obj.get("enabled")) is not bool:
        raise ValueError("自动同步设置无效")
    return obj["enabled"], _groups(obj.get("groups"))


def save_preferences(directory: Path, enabled: bool, groups) -> None:
    if type(enabled) is not bool:
        raise ValueError("自动同步设置无效")
    data = _encode(enabled=enabled, groups=_groups(groups))
    with _lock(directory):
        path = private_directory(config_directory(directory)) / _CONFIG
        commit({path: read(path)}, {path: data})


def _baseline(raw):
    if raw is None:
        return {}
    fields = _decode(raw).get("fields")
    if isinstance(fields, dict) and all(
        re.fullmatch(r"[A-Za-z0-9_.-]+", key) and isinstance(entry, dict)
        and set(entry) <= {"homes", "hash", "removed"}
        and isinstance(entry.get("homes"), dict)
        and all(isinstance(v, str) and re.fullmatch(r"[0-9]+:[0-9]+", v) for v in entry["homes"].values())
        and ("removed" not in entry or (isinstance(entry["removed"], str)
                                       and re.fullmatch("[a-f0-9]{64}", entry["removed"])))
        and isinstance(entry.get("hash"), str) and re.fullmatch("[a-f0-9]{64}", entry["hash"])
        for key, entry in fields.items()
    ):
        return fields
    raise ValueError("配置同步基线无效")


@dataclass(frozen=True)
class Plan:
    directory: Path
    groups: tuple[str, ...]
    homes: tuple[str, ...]
    changes: dict = field(repr=False)
    conflicts: dict
    sources: dict
    deletions: dict
    baseline_changed: bool
    resolutions: tuple
    fingerprint: tuple = field(repr=False)


def _prepare(directory, groups, resolutions, *, automatic_run=False):
    groups = _groups(groups)
    identities, values, missing, paths = {}, {}, set(), {}
    parsed = {}
    state = directory / _STATE
    before = {state: read(state)}
    previous = _baseline(before[state])
    for name in list_homes():
        home = home_path(name)
        if name == DEFAULT_HOME and (Path.home() / name).is_symlink():
            raise ValueError("主 Home 不能是链接")
        if not home.is_dir():
            continue
        info = home.stat()
        if info.st_uid != os.geteuid():
            raise ValueError("Home 目录不属于当前用户")
        identities[name] = f"{info.st_dev}:{info.st_ino}"
        path = paths[name] = home / "config.toml"
        raw = before[path] = read(path)
        if raw is None:
            missing.add(name)
        try:
            content = raw or b""
            if content not in parsed:
                parsed[content] = extract(content, groups)
            values[name] = parsed[content]
        except (ValueError, RecursionError, OverflowError):
            raise ValueError(f"{name} 的配置字段无效") from None
    if not values or len(set(identities.values())) != len(values):
        raise ValueError("未找到独立的 Home 目录")
    merged = merge(values, identities, missing, previous, groups, resolutions)
    after = {}
    for name, changes in merged.changes.items():
        path = paths[name]
        try:
            after[path] = render(before[path] or b"", changes)
        except (ValueError, RecursionError, OverflowError):
            raise ValueError(f"{name} 的配置无法安全更新") from None
        validate_persistent(path, after[path], changes, before)
    changed = previous != merged.baseline
    if changed:
        after[state] = _encode(fields=merged.baseline)
    # Automatic runs commit the original bytes under this lock. Only interactive
    # previews need a separate fingerprint for a later apply.
    fingerprint = () if automatic_run else (
        tuple(identities.items()),
        tuple(hashlib.sha256(data).digest() if data is not None else None for data in before.values()),
    )
    plan = Plan(directory, groups, tuple(values), merged.changes, merged.conflicts, merged.sources,
                merged.deletions, changed, tuple(resolutions.items()), fingerprint)
    return plan, before, after


def preview(directory: Path, groups, resolutions=None) -> Plan:
    return _prepare(directory, groups, resolutions or {})[0]


def _apply(plan):
    fresh, before, after = _prepare(plan.directory, plan.groups, dict(plan.resolutions))
    if fresh != plan:
        raise ValueError("Home、配置或同步基线已变更，请重新预览")
    if after:
        commit(before, after)


def apply(plan: Plan) -> None:
    with _lock(plan.directory):
        _apply(plan)


def automatic(directory: Path) -> None:
    """Keep a busy lock or invalid Home from disrupting native startup."""
    from .storage import log_note

    try:
        if not preferences(directory)[0]:
            return
        with _lock(directory):
            enabled, groups = preferences(directory)
            if not enabled:
                return
            plan, before, after = _prepare(directory, groups, {}, automatic_run=True)
            if after:
                commit(before, after)
            if plan.conflicts:
                log_note(directory, f"配置同步跳过 {len(plan.conflicts)} 个冲突字段，请在 F4 预览")
    except (ValueError, OSError, RuntimeError, OverflowError):
        log_note(directory, "自动配置同步暂未完成，请在 F4 检查")
