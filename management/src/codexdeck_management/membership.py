"""Edit a single Home membership under the existing Auto locks."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from codex_auto.cli import edit_settings
from codex_auto.rotation import RotationState

from .groups import GroupValue, group_value
from .homes import HomeRef, effective_group, saved_default, verify_home


@dataclass(frozen=True)
class RemovalImpact:
    default: bool
    selected: bool
    active: bool
    override: bool


def removal_impact(state: RotationState, group: str, default: str, home: str) -> RemovalImpact:
    return RemovalImpact(
        home == default,
        state.selected == group,
        effective_group(state) == group,
        os.environ.get("CODEX_AUTO_HOME_GROUP") == group,
    )


def edit_membership(
    directory: Path, home: HomeRef, group: str, expected: GroupValue, *,
    removal: RemovalImpact | None = None, en: bool = False,
) -> str:
    state = RotationState(directory)
    with edit_settings(directory) as settings, state.edit():
        verify_home(home)
        if group_value(state, group) != expected or (
            removal is not None and removal_impact(state, group, saved_default(settings), home.name) != removal
        ):
            raise ValueError(
                "Group or default changed. Review it and try again."
                if en else "组或默认设置已变更，请重新查看后再试"
            )
        members = state.groups[group]
        if removal is None:
            if home.name in members:
                raise ValueError("Home already in group" if en else "该 Home 已在组内")
            members.append(home.name)
        else:
            members.remove(home.name)
            if not members:
                del state.groups[group]
                state.auto_join.discard(group)
    target = f"{home.name} · {group}"
    if removal is None:
        return f"Joined · {target}" if en else f"已加入 · {target}"
    if len(expected.members) == 1:
        return f"Removed · {target} · Empty group deleted" if en else f"已移出 · {target} · 空组已删除"
    return f"Removed · {target}" if en else f"已移出 · {target}"
