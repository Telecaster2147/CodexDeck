from __future__ import annotations

import asyncio

from test_panel import Harness
from test_panel import auto_state as auto_state
from textual.widgets import Button, DataTable

from codex_auto.rotation import RotationState


def test_rotation_rows_keep_order_and_scope_when_folding(auto_state):
    state = RotationState(auto_state)
    with state.edit():
        state.groups["work"] = ["west", "absent", "north"]

    async def run():
        app = Harness(auto_state)
        async with app.run_test(size=(110, 26)) as pilot:
            await pilot.pause()
            page = app.quota_page
            page.browse_group("work")
            table = page.query_one(DataTable)
            fold = page.query_one("#quota-outsiders", Button)
            assert [str(row.label).strip() for row in table.ordered_rows] == [
                "1", "2", "3", "其他", "其他",
            ]
            assert not page._rows["absent"].exists
            assert str(fold.label) == "▾ 其他 Home (2) o"
            original_view = page._view

            table.move_cursor(row=4)
            assert page._selected_name() == "other"
            assert await pilot.click(fold)
            assert table.row_count == 3
            assert page._selected_name() == "north"
            assert "other" in page._rows
            assert page._view == original_view

            table.focus()
            await pilot.press("o")
            assert table.has_focus and table.row_count == 5
            assert page._selected_name() == "north"
            await pilot.resize_terminal(80, 24)
            assert page._selected_name() == "north"
            with state.edit():
                state.groups["work"] = ["north", "absent", "west"]
            page.refresh_page()
            assert table.has_focus and table.cursor_row == 0
            assert page._selected_name() == "north"

    asyncio.run(run())


def test_all_homes_show_every_group_and_preserve_selected_name(auto_state):
    state = RotationState(auto_state)
    state.set_group("side", ["north", "other"])

    async def run():
        app = Harness(auto_state)
        app.language = "en"
        async with app.run_test(size=(50, 20)) as pilot:
            await pilot.pause()
            page = app.quota_page
            table = page.query_one(DataTable)
            fold = page.query_one("#quota-outsiders", Button)
            page.browse_group("work")
            table.move_cursor(row=1)
            assert page._selected_name() == "north"
            assert str(fold.label) == "▾ Other Homes (2) o"
            fold.focus()

            page.browse_group(None)
            assert page._selected_name() == "north"
            assert not fold.display and table.has_focus
            assert str(table.get_cell("north", "groups")) == "side, work"
            assert str(table.get_cell(".codex", "groups")) == "—"
            assert all(row.label is None for row in table.ordered_rows)

            page.browse_group("side")
            assert page._selected_name() == "north"
            assert all(column.key.value != "groups" for column in table.ordered_columns)
            assert str(table.ordered_rows[0].label).strip() == "1"

    asyncio.run(run())
