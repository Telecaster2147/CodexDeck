"""Compact quota tables, keyboard navigation and theme changes."""

from __future__ import annotations

import asyncio

import pytest
from codexdeck.presentation.tui.theme import state_colors
from test_panel import Harness, auto_state, snapshot
from test_panel import auto_state as auto_state
from textual.widgets import Button, DataTable, Static

from codexdeck_management import panel_data
from codexdeck_management.groups import GroupEditor, GroupPicker
from codexdeck_management.homes import CreateHomeDialog


@pytest.mark.parametrize("size", [(50, 20), (60, 24), (80, 24), (120, 30)])
def test_responsive_master_detail_subcell_bars_and_dialogs(auto_state, size):
    width, height = size
    snapshot(auto_state, {"west": 15, "north": 65, "other": 90})

    async def run():
        app = Harness(auto_state)
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            page = app.quota_page
            assert page.has_class("quota-wide" if width >= 100 else "quota-narrow")
            list_panel = page.query_one("#quota-list-panel")
            detail_panel = page.query_one("#quota-detail-panel")
            if width >= 100:
                assert detail_panel.region.x > list_panel.region.x
            else:
                assert detail_panel.region.y >= list_panel.region.bottom

            stop_btn = page.query_one("#quota-stop", Button)
            assert not stop_btn.display

            visible_buttons = [b for b in page.query(Button) if b.display]
            assert all(b.region.right <= width and b.region.bottom <= height for b in visible_buttons)

            table = page.query_one(DataTable)
            west_short = table.get_row_at(0)[2]
            north_short = table.get_row_at(1)[2]
            other_short = table.get_row_at(3)[2]
            theme_colors = state_colors(app.current_theme.dark, app.current_theme.name)
            assert str(west_short.style) == theme_colors["success"]
            assert str(north_short.style) == theme_colors["warning"]
            assert str(other_short.style) == theme_colors["error"]  # 10% left, even outside the group

            assert table.cursor_foreground_priority == "renderable"
            if width >= 80:
                assert any(ch in str(west_short) for ch in panel_data.SUBCELL_BLOCKS[1:])
                assert panel_data.TRACK_CHAR in str(west_short)
                assert any("dim" in str(span.style) for span in west_short.spans)
                assert "85%" in str(west_short)
                if width >= 100:
                    detail_content = page.query_one("#quota-detail", Static).content
                    assert any(str(span.style) == theme_colors["success"] for span in detail_content.spans)
            else:
                assert str(west_short) == "85%"

            # Dialogs must fit without button overflow at every size.
            await pilot.click("#quota-groups")
            await pilot.pause()
            assert isinstance(app.screen, GroupPicker)
            assert all(
                b.region.right <= width and b.region.bottom <= height
                for b in app.screen.query(Button)
            )
            await pilot.click("#quota-group-edit")
            await pilot.pause()
            assert isinstance(app.screen, GroupEditor)
            assert all(
                b.region.right <= width and b.region.bottom <= height
                for b in app.screen.query(Button)
            )
            await pilot.press("escape")
            await pilot.pause()

            await pilot.click("#quota-create")
            await pilot.pause()
            assert isinstance(app.screen, CreateHomeDialog)
            assert all(
                b.region.right <= width and b.region.bottom <= height
                for b in app.screen.query(Button)
            )
            await pilot.press("escape")

    asyncio.run(run())
