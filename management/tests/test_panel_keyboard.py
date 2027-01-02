"""Keyboard-only access to Home actions and group dialogs."""

import asyncio

import pytest
from test_panel import Harness, wait_for
from test_panel import auto_state as auto_state
from textual.widgets import OptionList, SelectionList

from codex_auto.rotation import RotationState
from codexdeck_management.groups import GroupEditor


@pytest.mark.parametrize("language", ["zh", "en"])
def test_home_keyboard(auto_state, language):
    RotationState(auto_state).set_group("side", ["other"])

    async def run():
        app = Harness(auto_state)
        app.language = language
        async with app.run_test(size=(50, 20)) as pilot:
            await pilot.pause()
            page = app.quota_page
            await pilot.press("l")
            assert app.focused.id == "quota-detail-scroll"
            await pilot.press("down", "l", "y")
            assert app.focused.id == "quota-table"
            assert app.clipboard == str(auto_state.parent / ".multicodex" / "west")
            await pilot.press("m")
            assert app.screen.query("#quota-remove-membership")
            await pilot.press("escape", "M")
            assert app.focused.id == "quota-join-options"
            await pilot.press("escape", "plus")
            assert app.focused.id == "quota-group-name"
            await pilot.press("a", "e", "m", "y", "l", "b")
            assert app.focused.value == "aemylb"
            await pilot.press("escape", "b", "down", "enter")
            assert page._view.group == "side"
            assert RotationState(auto_state).selected == "work"
            await pilot.press("e")
            assert isinstance(app.screen, GroupEditor)
            assert app.focused.id == "quota-group-members"
            await pilot.press("tab", "space")
            assert isinstance(app.focused, SelectionList) and app.focused.selected
            await pilot.press("tab", "enter")
            assert len(app.screen.members) == 2
            await pilot.press("escape", "a")
            await wait_for(pilot, lambda: app.deck_task is None)
            state = RotationState(auto_state)
            assert state.selected == "side" and state.groups["side"] == ["other"]
            await pilot.press("g", "down", "enter")
            assert app.focused.id == "quota-group-choose"
            assert RotationState(auto_state).selected == "side"
            await pilot.press("enter")
            await wait_for(pilot, lambda: app.deck_task is None)
            assert RotationState(auto_state).selected == "work"

    asyncio.run(run())


def test_overflow_browses_only_memberships(auto_state):
    state = RotationState(auto_state)
    state.set_group("west", ["other"])
    for i in range(8):
        state.set_group(f"extra-{i}", ["west"])

    async def run():
        app = Harness(auto_state)
        async with app.run_test(size=(50, 20)) as pilot:
            await pilot.pause()
            await pilot.press("l")
            for _ in range(10):
                await pilot.press("tab")
                if app.focused.id == "quota-more-memberships":
                    break
            assert app.focused.id == "quota-more-memberships"
            await pilot.press("enter")
            assert app.screen.query_one(OptionList).option_count == 9
            await pilot.press("enter")
            assert app.quota_page._view.group == "extra-0"
            assert RotationState(auto_state).selected == "work"

    asyncio.run(run())
