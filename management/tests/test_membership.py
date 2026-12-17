from __future__ import annotations

import pytest

from codex_auto.cli import edit_settings, load_settings
from codex_auto.homes import HOME_SETTING
from codex_auto.rotation import RotationState
from codexdeck_management.groups import group_value
from codexdeck_management.homes import effective_group, home_ref
from codexdeck_management.membership import RemovalImpact, edit_membership


@pytest.fixture
def groups(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CODEX_AUTO_HOME_GROUP", raising=False)
    monkeypatch.delenv("CODEX_AUTO_DIR", raising=False)
    (tmp_path / ".codex").mkdir()
    for name in ("north", "west"):
        (tmp_path / ".multicodex" / name).mkdir(parents=True)
    directory = tmp_path / "auto"
    state = RotationState(directory)
    state.set_group("active", ["north", "west"])
    state.set_group("solo", ["west"], auto_join=True)
    state.select("active")
    return directory


def test_membership_appends_and_rejects_stale_order(groups):
    state = RotationState(groups)
    main_home = home_ref(".codex")
    stale = group_value(state, "active")
    state.set_group("active", ["west", "north"])
    with pytest.raises(ValueError, match="Group or default changed"):
        edit_membership(groups, main_home, "active", stale, en=True)
    edit_membership(groups, main_home, "active", group_value(state, "active"))
    assert RotationState(groups).groups == {
        "active": ["west", "north", ".codex"],
        "solo": ["west"],
    }


def test_removing_last_member_checks_default_and_preserves_override(groups, monkeypatch):
    monkeypatch.setenv("CODEX_AUTO_HOME_GROUP", "solo")
    state = RotationState(groups)
    state.select("solo")
    with edit_settings(groups) as settings:
        settings[HOME_SETTING] = "west"
    home = home_ref("west")
    expected = group_value(state, "solo")
    stale = RemovalImpact(default=False, selected=True, active=True, override=True)
    with pytest.raises(ValueError, match="Group or default changed"):
        edit_membership(groups, home, "solo", expected, removal=stale, en=True)
    impact = RemovalImpact(default=True, selected=True, active=True, override=True)
    edit_membership(groups, home, "solo", expected, removal=impact)
    state.load()
    assert state.groups == {"active": ["north", "west"]}
    assert state.selected is None
    assert effective_group(state) == "solo"
    assert state.auto_join == set()
    assert load_settings(groups)[HOME_SETTING] == "west"
    assert home.path.is_dir()


def test_replaced_home_is_never_joined(groups):
    target = home_ref(".codex")
    target.path.rename(target.path.with_name(".codex-old"))
    target.path.mkdir()
    state = RotationState(groups)
    expected = group_value(state, "active")
    with pytest.raises(ValueError, match="Home 目录已变化"):
        edit_membership(groups, target, "active", expected)
    assert group_value(RotationState(groups), "active") == expected
