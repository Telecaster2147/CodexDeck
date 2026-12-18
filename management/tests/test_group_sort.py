import asyncio
import time
from unittest.mock import Mock

import pytest
from test_panel import Harness, wait_for
from test_panel import auto_state as auto_state
from textual.widgets import Button, Select, SelectionList

from codex_auto.config_ui import edit_group
from codex_auto.group_sort import sort_members
from codex_auto.rotation import RotationState
from codex_auto.storage import write_auto_config
from codexdeck_management.groups import GroupEditor


def readings(directory):
    now = int(time.time())
    data = {}
    for name, short, week, reset in [
        ("west", 30, 80, 200), ("north", 90, 20, 400),
        ("other", 30, 80, 200), (".codex", 0, 0, -50),
    ]:
        data[name] = {"status": {
            "short": {"used": 100 - short, "reset": now + reset},
            "week": {"used": 100 - week, "reset": now + reset},
        }}
    write_auto_config(directory / "home-wake.json", data)


@pytest.mark.parametrize("mode,first", [
    ("w+", "north"), ("w-", "west"), ("h+", "west"), ("h-", "north"),
    ("r+", "west"), ("r-", "north"),
])
def test_group_order_and_cli_save(auto_state, mode, first):
    readings(auto_state)
    draft = [".codex", "west", "missing", "north", "other"]
    result, missing = sort_members(auto_state, draft, mode)
    assert missing == 2 and result[-2:] == [".codex", "missing"]
    assert result[0] == first and result.index("west") < result.index("other")
    panel = Mock()
    panel.read.side_effect = ["work", mode, ""]
    edit_group(panel, RotationState(auto_state))
    state = RotationState(auto_state)
    assert state.groups["work"] == [name for name in result if name in ("west", "north")]
    assert "work" in state.auto_join


def test_stale_revision_and_zero_balance(auto_state):
    readings(auto_state)
    state = RotationState(auto_state)
    state.mark_blocked("west", None)
    write_auto_config(auto_state / "home-wake.json", {
        "west": {"status": {"week": {"used": 90}}},
        "north": {"status": {"week": {"used": 100}}},
    })
    assert sort_members(auto_state, ["west", "north"], "w-") == (["north", "west"], 1)


@pytest.mark.parametrize("size", [(50, 20), (100, 30)])
def test_sort_buttons_undo_cancel_save(auto_state, size):
    readings(auto_state)

    async def run():
        app = Harness(auto_state)
        async with app.run_test(size=size) as pilot:
            await pilot.pause()

            async def edit():
                assert await pilot.click("#quota-groups")
                assert await pilot.click("#quota-group-edit")
                assert isinstance(app.screen, GroupEditor)
                return app.screen

            editor = await edit()
            joined = editor.query_one("#quota-group-members", SelectionList)
            first_line = joined.render_line(0).text
            assert "[ ]" in first_line and "▐" not in first_line and "▌" not in first_line
            mode_select = editor.query_one("#quota-sort-mode", Select)
            apply_btn = editor.query_one("#quota-sort-apply", Button)
            for mode, first in [
                ("w+", "north"), ("w-", "west"), ("h-", "north"),
                ("h+", "west"), ("r-", "north"), ("r+", "west"),
            ]:
                mode_select.value = mode
                apply_btn.press()
                await pilot.pause()
                assert editor.members[0] == first
            assert await pilot.click("#quota-undo")
            assert editor.members == ["north", "west"]
            assert all(b.region.bottom <= size[1] for b in editor.query(Button))
            await pilot.press("escape")
            assert RotationState(auto_state).groups["work"] == ["west", "north"]
            editor = await edit()
            editor.query_one("#quota-sort-mode", Select).value = "w+"
            await pilot.pause()
            assert await pilot.click("#quota-sort-apply")
            assert await pilot.click("#quota-group-save")
            await wait_for(pilot, lambda: app.deck_task is None)
            assert RotationState(auto_state).groups["work"] == ["north", "west"]

    asyncio.run(run())
