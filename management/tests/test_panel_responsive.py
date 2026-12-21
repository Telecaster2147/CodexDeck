"""Compact quota tables, keyboard navigation and theme changes."""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path

import pytest
from codexdeck.presentation.tui.theme import CUSTOM_THEMES, state_colors
from test_panel import Harness, rendered, snapshot, wait_for
from test_panel import auto_state as auto_state
from textual.app import App
from textual.widgets import Button, DataTable, Input, SelectionList, Static

from codex_auto import cli, quota
from codex_auto import homes as auto_homes
from codex_auto.homes import HOME_SETTING
from codex_auto.rotation import RotationState
from codex_auto.storage import write_auto_config
from codexdeck_management import panel_data
from codexdeck_management.groups import GroupEditor, GroupPicker
from codexdeck_management.homes import CreateHomeDialog
from codexdeck_management.panel import QuotaPage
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


def test_archive_populated_home_can_be_confirmed_on_narrow_screen(auto_state, monkeypatch):
    monkeypatch.setattr(auto_homes, "codex_home_in_use", lambda home: None)
    home = auto_homes.home_path("north")
    for index in range(30):
        (home / f".backup-{index:02}").write_text("fixture")
    write_auto_config(auto_state / "settings.json", {HOME_SETTING: "north"})
    state = RotationState(auto_state)
    state.set_group("solo", ["north"], auto_join=True)
    state.select("solo")

    async def run():
        app = Harness(auto_state)
        async with app.run_test(size=(50, 20)) as pilot:
            await pilot.pause()
            page = app.quota_page
            table = page.query_one(DataTable)
            north = next(i for i in range(table.row_count) if "north" in str(table.get_row_at(i)))
            table.move_cursor(row=north)
            await pilot.press("x")
            await wait_for(pilot, lambda: isinstance(app.screen, ChoiceDialog))
            assert await pilot.click("#quota-archive")
            await pilot.pause()
            assert app.screen.has_class("tone-warning")
            assert ".backup-29" in app.screen.explanation
            assert "删除空组 · solo" in app.screen.explanation
            assert "私有归档" in app.screen.explanation
            assert app.screen.query_one("#quota-confirm-delete", Button).disabled
            await pilot.press(*"north", "enter")
            await wait_for(pilot, lambda: not home.exists())
            archive = home.parent / ".retired/north/home"
            assert (archive / ".backup-29").read_text() == "fixture"
            await wait_for(pilot, lambda: app.deck_task is None)
            assert cli.load_settings(auto_state)[HOME_SETTING] == ".codex"
            reloaded = RotationState(auto_state)
            assert reloaded.selected is None and reloaded.groups == {"work": ["west"]}
            assert reloaded.auto_join == {"work"}

    asyncio.run(run())


def test_subcell_bar_dim_track_and_unknown_value():
    bar_82 = panel_data.subcell_bar(82, track_width=8, style="green", track_style="dim #7c8fa8")
    assert "82%" in str(bar_82)
    assert panel_data.TRACK_CHAR in str(bar_82)
    assert str(bar_82.style) == "green"
    assert any(str(span.style) == "dim #7c8fa8" for span in bar_82.spans)

    bar_zero = panel_data.subcell_bar(0, track_width=6, style="red")
    assert str(bar_zero) == f"{panel_data.TRACK_CHAR * 6}   0%"
    assert any(str(span.style) == "dim" for span in bar_zero.spans)

    bar_full = panel_data.subcell_bar(100, track_width=6, style="green")
    assert str(bar_full) == "██████ 100%"
    assert bar_full.spans == []

    bar_none = panel_data.subcell_bar(None, track_width=6, style="dim")
    assert str(bar_none) == f"{panel_data.TRACK_CHAR * 6}    —"
    assert any(str(span.style) == "dim" for span in bar_none.spans)


def test_semantic_theme_colors_adapt_to_light_dark_and_ansi(auto_state):
    snapshot(auto_state, {"west": 15, "north": 65, "other": 90})
    assert panel_data.quota_style(85) == "green"
    assert panel_data.quota_style(35) == "yellow"
    assert panel_data.quota_style(10) == "red"

    async def run():
        app = Harness(auto_state)
        for theme in CUSTOM_THEMES:
            app.register_theme(theme)
        app.theme = "textual-light"
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            page = app.quota_page
            table = page.query_one(DataTable)
            light = state_colors(False, "textual-light")
            assert str(table.get_row_at(0)[2].style) == light["success"]
            assert str(table.get_row_at(1)[2].style) == light["warning"]

            app.theme = "terminal-ansi"
            page.refresh_page()
            await pilot.pause()
            assert app.has_class("-theme-terminal-ansi")
            assert str(table.get_row_at(0)[2].style) == "green"

    asyncio.run(run())


def test_exhausted_marker_stays_red_when_previous_quota_is_stale(auto_state):
    from dataclasses import replace

    snapshot(auto_state, {"north": 10})
    RotationState(auto_state).mark_blocked("north", int(time.time()) + 3600)
    row = next(r for r in quota.read_quota(directory=auto_state).rows if r.name == "north")
    assert row.stale and not row.available and row.previous_week == 90

    async def run():
        app = Harness(auto_state)
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            page = app.quota_page
            red = page._semantic_style("red")
            for bars in (True, False):
                page._show_bars = bars
                name, status, short, week = page._cells(row)
                assert not name.style and status.style == red
                assert short.style == week.style == "dim"
                assert "90%" in str(week)
                partial = replace(row, week=90)
                assert page._cells(partial)[3].style == page._semantic_style("green")
            detail = page._detail_renderable(row, full=True)
            assert any(span.style == red and "不可用" in detail.plain[span.start:span.end]
                       for span in detail.spans)

    asyncio.run(run())


def test_f2_scope_hierarchy_and_control_budget(auto_state):
    async def run():
        app = Harness(auto_state)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            page = app.quota_page
            assert not page.query("#quota-guide")
            global_ids = {b.id for b in page.query("#quota-global-bar Button")}
            assert "quota-history" in global_ids
            assert not page.query("#quota-card-actions #quota-history")
            assert "当前 Home: west" in rendered(page, "#quota-detail-title")

            for size in ((50, 20), (80, 24), (100, 30), (120, 34)):
                await pilot.resize_terminal(*size)
                await pilot.pause()
                primary = [
                    b for b in page.query(Button).exclude(".quota-tab, .quota-membership-tag")
                    if b.display
                ]
                assert len(primary) <= 16, (size, [b.id for b in primary])
                assert all(str(b.label).strip() != "+" for b in page.query(Button) if b.display)
                if size[0] >= 80:
                    assert page.query_one("#quota-detail-title").display

            app.language = "en"
            page.apply_language("en")
            await pilot.pause()
            assert "Current Home: west" in rendered(page, "#quota-detail-title")
            assert str(page.query_one("#quota-create-group", Button).label) == "+ Group"
            assert str(page.query_one("#quota-history", Button).label) == "History h"
            assert str(page.query_one("#quota-settings", Button).label) == "Auto Info i"

    asyncio.run(run())


def test_explicit_home_is_not_presented_as_rotating(auto_state, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(Path.home() / ".multicodex" / "west"))
    state = RotationState(auto_state)
    view = quota.read_quota(state=state)
    config = panel_data.read_panel_config(auto_state, state, view)
    assert config.switch_enabled and config.blocker == "显式指定 Home"
    assert "自动轮换 暂停（终端设了 CODEX_HOME）" in config.render()
    assert "Rotation paused (CODEX_HOME set)" in config.render("en")

    async def run():
        app = Harness(auto_state)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            page = app.quota_page
            assert "自动轮换 暂停（终端设了 CODEX_HOME）" in rendered(page, "#quota-config")
            assert str(page.query_one("#quota-toggle", Button).label) == "轮换: 暂停 t"
            app.language = "en"
            page.apply_language("en")
            await pilot.pause()
            assert "Rotation paused (CODEX_HOME set)" in rendered(page, "#quota-config")
            assert str(page.query_one("#quota-toggle", Button).label) == "Auto: Paused t"
            await pilot.resize_terminal(100, 28)
            await pilot.pause()
            app.language = "zh"
            page.apply_language("zh")
            await pilot.pause()
            assert str(page.query_one("#quota-toggle", Button).label) == "自动轮换: 暂停 t"

    asyncio.run(run())


@pytest.mark.parametrize("size, lang, label", [
    ((120, 30), "zh", "未加入当前轮换组"),
    ((80, 24), "en", "Outside current rotation group"),
])
def test_outside_group_highlight(auto_state, size, lang, label):
    from dataclasses import replace

    snapshot(auto_state, {"west": 10, "other": 10})

    async def run():
        app = Harness(auto_state)
        app.language = lang
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            page = app.quota_page
            table = page.query_one(DataTable)
            warning = page._semantic_style("yellow")
            table.move_cursor(row=3)
            await pilot.pause()
            assert all(cell.style == "dim" for cell in table.get_row_at(3))
            detail = page.query_one("#quota-detail", Static).content
            assert any(span.style == warning and label in detail.plain[span.start:span.end]
                       for span in detail.spans)
            other = page._rows["other"]
            blocked = replace(other, status="不可用", available=False, short=None, stale=True)
            assert page._cells(blocked)[1].style == page._semantic_style("red")
            assert page._cells(blocked)[2].style == "dim"
            for view in (replace(page._view, group=None), replace(page._view, issue="missing")):
                page._view = view
                assert not page._cells(other)[0].style
                assert label not in page._detail_renderable(other, full=True).plain

    asyncio.run(run())


def test_narrow_50x20_with_task_bar_and_empty_memberships(auto_state):
    class ShellHarness(App):
        CSS_PATH = QuotaPage.CSS_PATH
        CSS = ".bar { height: 1; }"

        def __init__(self, directory: Path) -> None:
            super().__init__()
            self.quota_page = QuotaPage(directory)
            self.deck_active_homes = set()

        def compose(self):
            yield Static("Nav", classes="bar")
            yield Static("Task running…", classes="bar")
            yield self.quota_page
            yield Static("Footer", classes="bar")

    async def run():
        app = ShellHarness(auto_state)
        async with app.run_test(size=(50, 20)) as pilot:
            await pilot.pause()
            page = app.quota_page
            detail_panel = page.query_one("#quota-detail-panel")
            assert detail_panel.region.height >= 4
            assert detail_panel.region.bottom <= 19
            for button in page.query(Button):
                if button.display:
                    assert button.region.bottom <= 19, button.id
                    assert button.region.right <= 50, button.id
            # Select .codex (no group memberships) -> strip hidden when no other groups exist
            RotationState(auto_state).delete_group("work")
            page.refresh_page()
            await pilot.pause()
            assert not page.query_one("#quota-memberships").display

    asyncio.run(run())


@pytest.mark.parametrize("size", [(50, 20), (60, 22), (80, 24), (100, 30), (120, 36)])
def test_table_no_horizontal_scroll_scope_bounded_and_compact_headers(auto_state, size):
    for i in range(8):
        (Path(os.environ["HOME"]) / ".multicodex" / f"extra-{i}").mkdir(parents=True)
    state = RotationState(auto_state)
    state.set_group("work", ["west", "north", *(f"extra-{i}" for i in range(6))], auto_join=True)
    state.select("work")

    async def run():
        app = Harness(auto_state)
        app.language = "en"
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            page = app.quota_page
            table = page.query_one(DataTable)
            for target_group in ("work", None):
                page.browse_group(target_group)
                await pilot.pause()
                assert table.max_scroll_x == 0, (size, target_group, table.max_scroll_x)
                scope = page.query_one("#quota-batch-scope", Static)
                assert scope.region.right <= scope.parent.content_region.right
                headers = [str(col.label) for col in table.ordered_columns]
                if size[0] < 80:
                    assert headers[2] == "5h" and headers[3] == "Week"

    asyncio.run(run())


def test_modals_pin_actions_sync_monochrome_and_group_editor_ux(auto_state, monkeypatch):
    from codexdeck_management.panel_common import Choice

    monkeypatch.setenv("CODEX_HOME", str(Path.home() / ".multicodex" / "west"))
    state = RotationState(auto_state)
    for i in range(6):
        state.set_group(f"team-{i}", ["north"])

    async def run():
        app = Harness(auto_state)
        app.language = "en"
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            app.default_screen.add_class("monochrome")
            page = app.quota_page

            # 1. AutoSettings opens at top, actions pinned, English blocker translated, monochrome synced
            await pilot.press("i")
            await pilot.pause()
            assert isinstance(app.screen, ChoiceDialog)
            assert app.screen.has_class("monochrome")
            assert "Explicit Home override" in app.screen.explanation
            assert "显式指定" not in app.screen.explanation
            body = app.screen.query_one(".quota-dialog-body")
            assert body.scroll_y == 0
            assert app.screen.query_one("#quota-toggle-align").region.bottom < 24
            assert "Esc" in str(app.screen.query_one("#quota-cancel", Button).label)
            await pilot.press("escape")
            await pilot.pause()

            # 2. GroupEditor at 80x24 pins Save/Back/Delete in view, undo disabled, highlighted add/remove, position Enter
            await pilot.click("#quota-edit")
            await pilot.pause()
            assert isinstance(app.screen, GroupEditor)
            assert app.screen.has_class("monochrome")
            save_btn = app.screen.query_one("#quota-group-save", Button)
            cancel_btn = app.screen.query_one("#quota-cancel", Button)
            delete_btn = app.screen.query_one("#quota-group-delete", Button)
            assert save_btn.region.bottom < 24 and cancel_btn.region.bottom < 24 and delete_btn.region.bottom < 24
            assert save_btn.region.x < cancel_btn.region.x < delete_btn.region.x
            assert app.screen.query_one("#quota-undo", Button).disabled
            others = app.screen.query_one("#quota-group-unjoined", SelectionList)
            others.highlighted = 0
            await pilot.click("#quota-add")
            assert len(app.screen.members) == 3
            assert not app.screen.query_one("#quota-undo", Button).disabled
            assert not app.screen.query("#quota-position")
            assert not app.screen.query("#quota-move")
            assert not app.screen.query("#quota-swap")
            joined = app.screen.query_one("#quota-group-members", SelectionList)
            assert "[ ]" in joined.render_line(0).text
            assert "▐" not in joined.render_line(0).text
            joined.select(app.screen.members[0])
            await pilot.pause()
            assert "[x]" in joined.render_line(0).text
            joined.deselect_all()
            joined.highlighted = 2
            await pilot.click("#quota-set-position")
            await pilot.press("2", "enter")
            await pilot.pause()
            assert app.screen.members[1] in {".codex", "other"}
            await pilot.press("escape")
            await pilot.pause()

            # 3. Browse dialog wraps #quota-cancel in 1-row action bar
            await pilot.resize_terminal(50, 20)
            await pilot.pause()
            await pilot.click("#quota-more-tabs")
            await pilot.pause()
            cancel = app.screen.query_one("#quota-cancel", Button)
            assert cancel.region.height == 1 and cancel.region.bottom < 20
            await pilot.press("escape")
            await pilot.pause()

            # 4. ChoiceDialog with 3 long buttons stacks cleanly at 50x20 without clipping
            app.push_screen(ChoiceDialog(
                "Quit while tasks run",
                "Task 1\nTask 2",
                (
                    Choice("wait", "Wait for tasks to finish"),
                    Choice("stop", "Stop cancellable & quit", "warning"),
                ),
            ))
            await pilot.pause()
            for btn in app.screen.query(Button):
                assert btn.region.right < 50 and btn.region.bottom < 20
            await pilot.press("escape")
            await pilot.pause()

            # 5. Remove Home puts Archive before Delete and shows confirm mismatch error on Enter
            monkeypatch.setattr(auto_homes, "codex_home_in_use", lambda *_: None)
            page.browse_group("work")
            await pilot.pause()
            await pilot.press("x")
            await wait_for(pilot, lambda: isinstance(app.screen, ChoiceDialog))
            archive_btn = app.screen.query_one("#quota-archive", Button)
            purge_btn = app.screen.query_one("#quota-purge", Button)
            assert archive_btn.region.x < purge_btn.region.x
            await pilot.click("#quota-archive")
            await pilot.pause()
            app.screen.query_one(Input).value = "wrong"
            await pilot.press("enter")
            await pilot.pause()
            assert "west" in str(app.screen.query_one("#quota-confirm-error", Static).content)
            await pilot.press("escape")

    asyncio.run(run())
