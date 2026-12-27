from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest
from textual.app import App
from textual.widgets import Button, Input, OptionList, Static

from codex_auto.quota_view import QuotaTotal, QuotaView
from codex_auto.rotation import RotationState
from codexdeck_management.groups import (
    GroupEdit,
    GroupNameChange,
    GroupNameDialog,
    GroupPicker,
    GroupValue,
    apply_group_name_change,
    choose_group,
    group_choice,
)


class Harness(App):
    CSS_PATH = GroupPicker.CSS_PATH
    language = "zh"


@pytest.fixture
def state(tmp_path):
    state = RotationState(tmp_path)
    with state.edit():
        state.groups = {"work": ["west", "north"], "backup": ["east"]}
        state.auto_join = {"work"}
        state.selected = "work"
    return state


def test_group_names_preserve_order_and_only_rename_updates_selection(state):
    directory = state.path.parent
    change = GroupNameChange("work", "extra", GroupValue(("west", "north"), True), copy=True)
    apply_group_name_change(directory, change)
    state.load()
    assert state.selected == "work"
    assert state.groups["extra"] == ["west", "north"]
    assert state.auto_join == {"work", "extra"}

    apply_group_name_change(directory, replace(change, name="main", copy=False))
    state.load()
    assert state.selected == "main"
    assert state.groups == {"main": ["west", "north"], "extra": ["west", "north"], "backup": ["east"]}
    assert state.auto_join == {"main", "extra"}


def test_group_name_change_checks_source_and_destination_under_lock(state):
    directory = state.path.parent
    change = GroupNameChange("work", "backup", GroupValue(("west", "north"), True), copy=False)
    with pytest.raises(ValueError, match="组名已存在"):
        apply_group_name_change(directory, change)
    with state.edit():
        state.groups["work"].reverse()
    with pytest.raises(ValueError, match="原组已在其他窗口更改"):
        apply_group_name_change(directory, replace(change, name="extra"))
    state.load()
    assert state.groups == {"work": ["north", "west"], "backup": ["east"]}
    assert state.selected == "work"


@pytest.mark.parametrize("language,override", [("zh", None), ("en", "backup")])
def test_group_picker_browsing_and_explicit_enable(state, language, override):
    async def run():
        app = Harness()
        app.language = language
        results = []
        summary = QuotaView(
            "work", None, (), QuotaTotal(80, 1, 2), QuotaTotal(145, 2, 2),
            None, None, None, None, False, True, 1,
        )
        weekly = replace(summary, short=QuotaTotal(None, 0, 1, not_applicable=1))
        screen = GroupPicker(state, override, summaries={"work": summary, "backup": weekly})
        async with app.run_test(size=(50, 20)) as pilot:
            app.push_screen(screen, results.append)
            await pilot.pause()
            options = screen.query_one(OptionList)
            work = str(options.get_option_at_index(2).prompt)
            assert "5h 80%" in work and "145%" in work
            backup = str(options.get_option_at_index(1).prompt)
            assert ("5h N/A" if language == "en" else "5h 不适用") in backup
            current = str(options.get_option_at_index(1 if override else 2).prompt)
            assert ("Current" if override else "当前") in current
            assert all(button.region.right <= 50 for button in screen.query(Button))
            await pilot.press("up", "enter")
            assert app.screen is screen and results == []
            assert RotationState(state.path.parent).selected == "work"
            options.highlighted = 2 if override else 1
            await pilot.pause()
            preview = str(screen.query_one("#quota-group-preview", Static).content)
            assert ("west → north" if override else "east") in preview
            assert await pilot.click("#quota-group-choose")
            assert results == [group_choice(state, "work" if override else "backup")]
            choose_group(state.path.parent, results[0])
            assert RotationState(state.path.parent).selected == results[0].name

    asyncio.run(run())


def test_group_picker_routes_copy_and_delete(state):
    async def run():
        app = Harness()
        results = []
        async with app.run_test(size=(50, 20)) as pilot:
            picker = GroupPicker(state, None)
            app.push_screen(picker, results.append)
            await pilot.pause()
            assert await pilot.click("#quota-group-rename")
            assert isinstance(app.screen, GroupNameDialog)
            await pilot.press("escape")
            assert app.screen is picker and results == []
            assert await pilot.click("#quota-group-copy")
            assert isinstance(app.screen, GroupNameDialog)
            app.screen.query_one(Input).value = "backup"
            await pilot.press("enter")
            assert "已存在" in str(app.screen.query_one("#quota-edit-status", Static).content)
            app.screen.query_one(Input).value = "extra"
            await pilot.press("enter")
            assert results == [
                GroupNameChange("work", "extra", GroupValue(("west", "north"), True), True),
            ]
            app.push_screen(GroupPicker(state, None), results.append)
            await pilot.pause()
            assert await pilot.click("#quota-group-delete")
            assert results[-1] == GroupEdit("work", GroupValue(("west", "north"), True), None)
            assert RotationState(state.path.parent).selected == "work"

    asyncio.run(run())
