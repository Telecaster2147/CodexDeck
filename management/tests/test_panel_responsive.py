"""Compact quota tables, keyboard navigation and theme changes."""

from __future__ import annotations

import asyncio

import pytest
from codexdeck.presentation.tui.theme import state_colors
from test_panel import Harness, auto_state, rendered, snapshot, wait_for
from test_panel import auto_state as auto_state
from textual.widgets import Button, DataTable, Static

from codex_auto import cli, quota
from codex_auto.rotation import RotationState
from codexdeck_management import panel_data
from codexdeck_management.groups import GroupEditor, GroupPicker
from codexdeck_management.homes import CreateHomeDialog
from codexdeck_management.panel_common import ChoiceDialog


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


def test_keyboard_parity_and_bilingual_integration(auto_state, monkeypatch):
    snapshot(auto_state, {"west": 20, "north": 40, "other": 5})
    state = RotationState(auto_state)
    state.mark_blocked("west", None)
    monkeypatch.setattr(cli, "resolve_real_codex", lambda *args: "fixture")
    probed = []
    woken = []

    def refresh(binary, directory, names, *, stop, receipts=None):
        probed.append(names)
        for name in names:
            yield name, quota.QuotaRefresh("可用", "可用", None, name == "west")

    monkeypatch.setattr(quota, "refresh_quota", refresh)
    monkeypatch.setattr(
        quota,
        "wake_quota",
        lambda binary, directory, names, **kwargs: woken.append(names),
    )

    async def run():
        app = Harness(auto_state)
        app.language = "zh"
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            page = app.quota_page
            table = page.query_one(DataTable)
            assert table.cursor_row == 0

            # j/k navigation
            await pilot.press("j")
            assert table.cursor_row == 1
            await pilot.press("k")
            assert table.cursor_row == 0

            # Enter opens detail modal
            await pilot.press("enter")
            await pilot.pause()
            assert isinstance(app.screen, ChoiceDialog)
            assert "west" in app.screen.title_text
            await pilot.press("escape")
            await pilot.pause()

            # x is blocked on default .codex Home
            table.move_cursor(row=2)
            await pilot.pause()
            await pilot.press("x")
            await pilot.pause()
            assert not isinstance(app.screen, ChoiceDialog)
            table.move_cursor(row=0)
            await pilot.pause()

            # r / W / g / h / i / d / c / t / n keyboard parity
            await pilot.press("r")
            assert not isinstance(app.screen, ChoiceDialog)
            await wait_for(pilot, lambda: app.deck_task is None and len(probed) == 1)
            await pilot.press("W")
            assert isinstance(app.screen, ChoiceDialog)
            assert await pilot.click("#quota-confirm-wake")
            await wait_for(pilot, lambda: app.deck_task is None and len(woken) == 1)
            await pilot.press("g")
            assert isinstance(app.screen, GroupPicker)
            await pilot.press("escape")
            await pilot.press("h")
            assert isinstance(app.screen, ChoiceDialog)
            await pilot.press("escape")
            await pilot.press("i")
            assert isinstance(app.screen, ChoiceDialog)
            await pilot.press("escape")
            await pilot.press("n")
            assert isinstance(app.screen, CreateHomeDialog)
            await pilot.press("escape")
            await pilot.press("c")
            assert isinstance(app.screen, ChoiceDialog)
            await pilot.press("escape")
            await pilot.press("d")
            await wait_for(pilot, lambda: app.deck_task is None)
            await pilot.press("t")
            await wait_for(pilot, lambda: app.deck_task is None)

            # Bilingual integration hooks
            zh_hints = page.footer_hints("zh")
            en_hints = page.footer_hints("en")
            assert len(zh_hints) >= 5 and all(len(item) == 3 for item in zh_hints)
            assert len(en_hints) >= 5 and all(len(item) == 3 for item in en_hints)
            zh_cmds = page.palette_commands("zh")
            en_cmds = page.palette_commands("en")
            assert len(zh_cmds) >= 10 and all(callable(cb) for _, _, cb in zh_cmds)
            assert len(en_cmds) >= 10 and all(callable(cb) for _, _, cb in en_cmds)

            app.language = "en"
            page.apply_language("en")
            await pilot.pause()
            assert "ready" in rendered(page, "#quota-summary")
            assert "Next default" in rendered(page, "#quota-config")
            assert "Switch off" in rendered(page, "#quota-config")
            assert panel_data.translate_blocker("当前 Home 不在轮换组", "en") == "Current Home not in group"
            assert panel_data.translate_blocker("环境变量覆盖 CODEX_API_KEY", "en") == "Env override CODEX_API_KEY"
            assert panel_data.translate_blocker("轮换组不存在：work", "en") == "Group not found: work"
            assert "Check Group r" in str(page.query_one("#quota-refresh", Button).label)
            assert str(table.get_row_at(1)[1]) == "Wake skipped"

    asyncio.run(run())
