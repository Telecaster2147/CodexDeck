"""Ordered Home groups and locally observed quota recovery times."""

from __future__ import annotations

import fcntl
import json
import os
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from codexdeck.xdg import private_directory

from .constants import AUTO_DIR, config_directory
from .homes import DEFAULT_HOME, HOME_NAME, home_path, list_homes
from .storage import write_auto_config

QuotaVersion = tuple[int, bool, int | None]

ROTATION_OVERRIDES = ("CODEX_ACCESS_TOKEN", "CODEX_API_KEY", "CODEX_SQLITE_HOME")


def rotation_blocker(home: Path, enabled: bool, members: list[str]) -> str | None:
    if os.environ.get("CODEX_NO_AUTO_SWITCH") == "1":
        return "环境变量关闭"
    if not enabled:
        return "开关关闭"
    if not members:
        return "未选择轮换组"
    existing = set(list_homes())
    if not any(name in existing and home_path(name) == home for name in members):
        return "当前 Home 不在轮换组"
    if os.environ.get("CODEX_HOME"):
        return "显式指定 Home"
    overrides = [name for name in ROTATION_OVERRIDES if os.environ.get(name)]
    if overrides:
        return "环境变量覆盖 " + ", ".join(overrides)
    return None


def _valid_name(name: str) -> bool:
    return name == DEFAULT_HOME or HOME_NAME.fullmatch(name) is not None


def rotation_home_exists(name: str) -> bool:
    """A saved member may disappear while another window is choosing a Home."""
    try:
        return home_path(name).is_dir()
    except (OSError, ValueError):
        return False


def rotation_order(members: list[str], source: str, preferred: str | None) -> list[str]:
    """Keep the launch group. A removed source has no successor, so start at the head."""
    if source in members:
        index = members.index(source)
        order = members[index + 1:] + members[:index]
    else:
        order = members.copy()
    if preferred is not None and preferred in order:
        order.remove(preferred)
        order.insert(0, preferred)
    return order


@contextmanager
def rotation_lock(directory: Path, *, shared: bool = False) -> Generator[None]:
    private_directory(directory)
    with (directory / "home-rotation.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH if shared else fcntl.LOCK_EX)
        yield


class RotationState:
    def __init__(self, directory: Path = AUTO_DIR):
        self.path = directory / "home-rotation.json"
        config = config_directory(directory)
        self.group_file = config / "groups.json" if config != directory else None
        self.groups: dict[str, list[str]] = {}
        self.selected: str | None = None
        self.blocked: dict[str, int | None] = {}
        self.quota_revision: dict[str, int] = {}
        self.block_reasons: dict[str, str] = {}
        self.load()

    def load(self) -> None:
        try:
            raw = json.loads(self.path.read_bytes())
        except FileNotFoundError:
            raw = {}
        if not isinstance(raw, dict):
            raise ValueError("Home 轮换配置无效")
        group_data = raw
        self._legacy_groups = False
        if self.group_file is not None:
            try:
                group_data = json.loads(self.group_file.read_bytes())
            except FileNotFoundError:
                self._legacy_groups = any(key in raw for key in ("groups", "selected", "auto_join"))
            if not isinstance(group_data, dict):
                raise ValueError("Home 轮换组配置无效")
        groups = group_data.get("groups", {})
        blocked = raw.get("blocked", {})
        quota_revision = raw.get("quota_revision", {})
        block_reasons = raw.get("block_reasons", {})
        selected = group_data.get("selected")
        auto_join = group_data.get("auto_join", [])
        if (
            not isinstance(groups, dict)
            or any(
                not HOME_NAME.fullmatch(name)
                or not isinstance(members, list)
                or not members
                or any(not isinstance(h, str) or not _valid_name(h) for h in members)
                or len(set(members)) != len(members)
                for name, members in groups.items()
            )
            or (selected is not None and (
                not isinstance(selected, str) or not HOME_NAME.fullmatch(selected)
            ))
            or not isinstance(auto_join, list)
            or any(not isinstance(group, str) or group not in groups for group in auto_join)
            or not isinstance(blocked, dict)
            or any(
                not _valid_name(name)
                or (until is not None and (type(until) is not int or not 0 < until < 253402214400))
                for name, until in blocked.items()
            )
            or not isinstance(block_reasons, dict)
            or any(not _valid_name(name) or reason not in ("quota", "workspace")
                   for name, reason in block_reasons.items())
            or not isinstance(quota_revision, dict)
            or any(
                not _valid_name(name) or type(revision) is not int or revision < 1
                for name, revision in quota_revision.items()
            )
        ):
            raise ValueError("Home 轮换配置无效")
        self.groups, self.selected, self.blocked = groups, selected, blocked
        self.auto_join = set(auto_join)
        self.quota_revision = quota_revision
        self.block_reasons = block_reasons

    def _group_data(self):
        return {
            "groups": {key: list(members) for key, members in self.groups.items()},
            "auto_join": sorted(self.auto_join),
            "selected": self.selected,
        }

    @contextmanager
    def edit(self) -> Generator[None]:
        with rotation_lock(self.path.parent):
            self.load()
            before = self._group_data()
            yield
            if self.selected in before["groups"] and self.selected not in self.groups:
                self.selected = None
            state = {
                "blocked": self.blocked,
                "quota_revision": self.quota_revision,
                "block_reasons": self.block_reasons,
            }
            groups = self._group_data()
            if self.group_file is None:
                state.update(groups)
            elif self._legacy_groups or groups != before:
                # Save the groups before retiring the combined format. Quota-only
                # updates on a migrated installation never rewrite user preferences.
                write_auto_config(self.group_file, groups)
            write_auto_config(self.path, state)

    def set_group(
        self, name: str, members: list[str], *, auto_join: bool | None = None,
    ) -> None:
        if not HOME_NAME.fullmatch(name):
            raise ValueError("组名须为 1–48 位英文字母、数字、下划线或短横线，以字母或数字开头")
        with self._group_edit(name):
            if not members or len(set(members)) != len(members) or set(members) - set(list_homes()):
                raise ValueError("请按顺序指定已存在且互不重复的 Home")
            self.groups[name] = members.copy()
            if auto_join is True:
                self.auto_join.add(name)
            elif auto_join is False:
                self.auto_join.discard(name)

    @contextmanager
    def _group_edit(self, name: str) -> Generator[None]:
        original = self.groups.get(name), name in self.auto_join
        with self.edit():
            if original != (self.groups.get(name), name in self.auto_join):
                raise ValueError("另一个窗口已修改该组，请重新打开后编辑")
            yield

    def register_home(
        self, name: str, extra_group: str | None = None, *, create: Callable[[], Path] | None = None
    ) -> list[str]:
        joined = []
        with self._home_change(name), self.edit():
            if create is not None:
                create()
            self.set_quota_marker(name, blocked=False, until=None)
            for group, members in self.groups.items():
                if group in self.auto_join or group == extra_group:
                    if name not in members:
                        members.append(name)
                    joined.append(group)
        return joined

    def select(self, name: str | None) -> None:
        with self.edit():
            if name is not None and name not in self.groups:
                raise ValueError("找不到该轮换组")
            self.selected = name

    def delete_group(self, name: str) -> None:
        with self._group_edit(name):
            if name not in self.groups:
                raise ValueError("找不到该轮换组")
            self._drop_group(name)

    def _drop_group(self, name: str) -> None:
        del self.groups[name]
        self.auto_join.discard(name)

    def deletion_groups(self, home: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
        affected = tuple(sorted(group for group, members in self.groups.items() if home in members))
        return affected, tuple(group for group in affected if self.groups[group] == [home])

    def forget_home(self, name: str, *, remove: Callable[[], None] | None = None) -> None:
        with self._home_change(name), self.edit():
            if remove is not None:
                remove()
            for group, members in list(self.groups.items()):
                remaining = [member for member in members if member != name]
                if remaining:
                    self.groups[group] = remaining
                else:
                    self._drop_group(group)
            self.set_quota_marker(name, blocked=False, until=None)

    @contextmanager
    def _home_change(self, name: str) -> Generator[None]:
        # Coordinate with quota workers, which take this lock before editing state.
        from .home_wake import load_snapshots, quota_probe_lock

        with quota_probe_lock(self.path.parent) as acquired:
            if not acquired:
                raise ValueError("额度查询正在进行，请稍后重试")
            saved = load_snapshots(self.path.parent)
            yield
            if name in saved:
                del saved[name]
                write_auto_config(self.path.parent / "home-wake.json", saved)

    def set_quota_marker(
        self, name: str, *, blocked: bool, until: int | None, reason: str = "quota",
    ) -> None:
        """Update a marker within edit(), including writes of the same value."""
        self.quota_revision[name] = self.quota_revision.get(name, 0) + 1
        if blocked:
            self.blocked[name] = until
            self.block_reasons[name] = reason
        else:
            self.blocked.pop(name, None)
            self.block_reasons.pop(name, None)

    def quota_version(self, name: str) -> QuotaVersion:
        return (
            self.quota_revision.get(name, 0),
            name in self.blocked,
            self.blocked.get(name),
        )

    def mark_blocked(self, name: str, until: int | None, *, workspace: bool = False) -> None:
        with self.edit():
            self.set_quota_marker(
                name, blocked=True, until=until, reason="workspace" if workspace else "quota",
            )

    def clear_block(self, name: str) -> None:
        with self.edit():
            self.set_quota_marker(name, blocked=False, until=None)

    def members(self, group: str | None) -> list[str]:
        if group is None:
            return []
        if group not in self.groups:
            raise ValueError("找不到该轮换组")
        return self.groups[group]

    def available(self, name: str, now: float) -> bool:
        return name not in self.blocked

    def pending_version(self, name: str, now: float) -> QuotaVersion | None:
        until = self.blocked.get(name)
        return self.quota_version(name) if until is not None and until <= now else None

    def marker_status(self, name: str, now: float) -> str:
        if self.available(name, now):
            return "可用"
        if self.pending_version(name, now) is not None:
            return "到期待查"
        reason = "不可用 · 工作区受限 · " if self.block_reasons.get(name) == "workspace" else "不可用 · "
        until = self.blocked[name]
        if until is None:
            return reason + "恢复时间未知"
        return reason + "刷新 " + datetime.fromtimestamp(until).astimezone().strftime("%m-%d %H:%M %Z")

    def status(self, name: str, now: float) -> str:
        if not rotation_home_exists(name):
            return "目录缺失"
        return self.marker_status(name, now)

    def next_home(
        self, members: list[str], after: str, tried: set[str], *, preferred: str | None = None,
    ) -> str | None:
        now = time.time()
        return next(
            (
                name
                for name in rotation_order(members, after, preferred)
                if name not in tried
                and self.available(name, now)
                and rotation_home_exists(name)
            ),
            None,
        )
