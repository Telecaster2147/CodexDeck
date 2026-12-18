from __future__ import annotations

import asyncio
import os
import threading
import time
from pathlib import Path

import pytest
from codexdeck.presentation.tui.theme import CUSTOM_THEMES, state_colors
from textual.app import App
from textual.widgets import Button, Checkbox, DataTable, Input, OptionList, SelectionList, Static

from codex_auto import cli, quota
from codex_auto import homes as auto_homes
from codex_auto.homes import HOME_SETTING
from codex_auto.rotation import RotationState
from codex_auto.storage import write_auto_config
from codexdeck_management import panel_data, tasks
from codexdeck_management.groups import GroupEditor, GroupPicker
from codexdeck_management.homes import CreateHomeDialog
from codexdeck_management.panel import QuotaPage, compact_summary
from codexdeck_management.panel_common import ChoiceDialog


@pytest.fixture
def auto_state(tmp_path, monkeypatch):
    for key in (*panel_data.OVERRIDES, HOME_SETTING):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    directory = tmp_path / "auto"
    monkeypatch.setattr(tasks, "AUTO_DIR", directory)
    monkeypatch.setattr(panel_data, "AUTO_DIR", directory)
    (tmp_path / ".codex").mkdir()
    for name in ("north", "west", "other"):
        (tmp_path / ".multicodex" / name).mkdir(parents=True)
    state = RotationState(directory)
    state.set_group("work", ["west", "north"], auto_join=True)
    state.select("work")
    return directory


def snapshot(directory, values):
    now = int(time.time())
    write_auto_config(directory / "home-wake.json", {
        name: {
            "checked_at": now,
            "status": {
                "short": {"used": used, "reset": now + 300},
                "week": {"used": used, "reset": now + 600},
            },
        }
        for name, used in values.items()
    })


class Harness(App):
    CSS_PATH = QuotaPage.CSS_PATH

    def __init__(self, directory: Path) -> None:
        super().__init__()
        self.quota_page = QuotaPage(directory)
        self.deck_task = None
        self.deck_active_homes = set()

    def compose(self):
        yield self.quota_page


async def wait_for(pilot, predicate):
    for _ in range(40):
        if predicate():
            return
        await pilot.pause(0.02)
    assert predicate()


def rendered(widget, selector):
    return str(widget.query_one(selector, Static).content)


@pytest.mark.parametrize("width", [50, 80, 120])
def test_quota_layout_local_status_and_history(auto_state, width):
    snapshot(auto_state, {"west": 20, "north": 40, "other": 5})
    (auto_state / "codex-auto.log").write_text(
        f"{time.strftime('[%Y-%m-%d %H:%M:%S]')} profile={auto_homes.home_path('west')} "
        "自动续接已打开原会话 · 会话=PRIVATE_FIXTURE\n",
    )

    async def run():
        app = Harness(auto_state)
        app.deck_active_homes = {auto_homes.home_path("west")}
        async with app.run_test(size=(width, 20)) as pilot:
            await pilot.pause()
            page = app.quota_page
            assert "5h 140%" in rendered(page, "#quota-summary")
            detail = rendered(page, "#quota-detail")
            assert "west" in detail and "运行中" in detail and "5h 重置" in detail
            table = page.query_one(DataTable)
            assert [str(table.get_row_at(index)[0]) for index in range(table.row_count)] == [
                "● west", "north", ".codex [默认]", "other",
            ]
            assert all(button.region.right <= width for button in page.query(Button))
            assert await pilot.click("#quota-history")
            assert isinstance(app.screen, ChoiceDialog)
            assert "自动续接已打开原会话" in app.screen.explanation
            assert "PRIVATE_FIXTURE" not in app.screen.explanation
            assert str(auto_homes.home_path("west")) not in app.screen.explanation
            await pilot.press("escape")
            assert isinstance(app.focused, Button)
            await pilot.resize_terminal(width, 28)

    asyncio.run(run())
    assert "5h 140%" in compact_summary(100)


def test_refresh_preserves_totals_until_partial_result_finishes(auto_state, monkeypatch):
    snapshot(auto_state, {"west": 20, "north": 40, "other": 5})
    released = threading.Event()
    requested = []
    wakes = []
    monkeypatch.setattr(cli, "resolve_real_codex", lambda *args: "fixture")
    monkeypatch.setattr(quota, "wake_quota", lambda *args, **kwargs: wakes.append(args))

    def refresh(binary, directory, names, *, stop, receipts=None):
        requested.append(names)
        snapshot(directory, {"west": 50, "north": 40, "other": 5})
        state = RotationState(directory)
        entry = quota.load_snapshots(directory)["west"]
        receipts["west"] = quota.QuotaReceipt(
            quota.quota_row(state, "west", time.time(), entry, exists=True, in_scope=False),
            0, "",
        )
        yield "west", quota.QuotaRefresh("可用", "可用", None, True)
        if released.wait(4):
            yield "north", quota.QuotaRefresh("可用", "可用", "查询超时", False)

    monkeypatch.setattr(quota, "refresh_quota", refresh)

    async def run():
        app = Harness(auto_state)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            page = app.quota_page
            assert page._view.group == "work"
            try:
                assert await pilot.click("#quota-refresh")
                await wait_for(pilot, lambda: "额度查询 1/2" in rendered(page, "#quota-receipt"))
                assert "5h 140%" in rendered(page, "#quota-summary")
                table = page.query_one(DataTable)
                assert "50%" in str(table.get_row_at(0)[2])
            finally:
                released.set()
            await wait_for(pilot, lambda: app.deck_task is None)
            assert "5h 50%" in rendered(page, "#quota-summary")
            assert "部分查询完成" in rendered(page, "#quota-receipt")
            assert str(table.get_row_at(1)[1]) == "查询失败"
            assert "60%" in str(table.get_row_at(1)[2])
            assert str(table.get_row_at(1)[2].style) == "dim"

    asyncio.run(run())
    assert requested == [["west", "north"]]
    assert wakes == []


def test_query_and_wake_reports_sent_and_confirmation_separately(auto_state, monkeypatch):
    write_auto_config(auto_state / "home-wake.json", {
        "north": {"identity": "sample", "outcome": "blocked",
                  "status": {"week": {"used": 100, "reset": int(time.time()) + 500}}},
    })
    delivered = threading.Event()
    requested = []
    monkeypatch.setattr(cli, "resolve_real_codex", lambda *args: "fixture")

    def refresh(binary, directory, names, *, stop, receipts=None):
        requested.append(names)
        for name in names:
            yield name, quota.QuotaRefresh("可用", "可用", None, name == "west")

    def wake(binary, directory, names, *, stop, on_progress, group):
        assert group == "work"
        assert names == ["west"]
        on_progress("west", "pending", None)
        on_progress("west", "sent", None)
        if delivered.wait(4):
            on_progress("west", "confirmed", None)

    monkeypatch.setattr(quota, "refresh_quota", refresh)
    monkeypatch.setattr(quota, "wake_quota", wake)

    async def run():
        app = Harness(auto_state)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            assert await pilot.click("#quota-wake")
            assert isinstance(app.screen, ChoiceDialog)
            assert "hi" in app.screen.explanation
            assert await pilot.click("#quota-confirm-wake")
            table = app.quota_page.query_one(DataTable)
            try:
                await wait_for(pilot, lambda: str(table.get_row_at(0)[1]) == "已发待核")
                assert str(table.get_row_at(1)[1]).startswith("不可用")
                assert app.quota_page._progress["north"].reason == "周额度已耗尽"
            finally:
                delivered.set()
            await wait_for(pilot, lambda: app.deck_task is None)
            assert str(table.get_row_at(0)[1]) == "唤醒确认"

    asyncio.run(run())
    assert requested == [["west", "north"]]


def test_scoped_wake_allows_config_changes_with_pinned_targets(auto_state, monkeypatch):
    snapshot(auto_state, {"west": 20, "north": 40, "other": 5})
    RotationState(auto_state).set_group("alternate", ["other"])
    released = threading.Event()
    queried, woken = [], []
    monkeypatch.setattr(cli, "resolve_real_codex", lambda *args: "fixture")

    def refresh(binary, directory, names, *, stop, receipts=None):
        queried.extend(names)
        if released.wait(6):
            yield "west", quota.QuotaRefresh("可用", "可用", None, True)
            yield "north", quota.QuotaRefresh("可用", "可用", "查询超时", False)

    def wake(binary, directory, names, *, stop, on_progress, group):
        woken.extend((group, name) for name in names)

    monkeypatch.setattr(quota, "refresh_quota", refresh)
    monkeypatch.setattr(quota, "wake_quota", wake)

    async def run():
        app = Harness(auto_state)
        page = app.quota_page
        async with app.run_test(size=(120, 28)) as pilot:
            await pilot.pause()
            assert page._view.group == "work"
            assert await pilot.click("#quota-wake")
            assert await pilot.click("#quota-confirm-wake")
            try:
                await wait_for(pilot, lambda: bool(queried))
                for action in ("refresh", "refresh-one", "wake", "create", "delete", "clear"):
                    assert page.query_one(f"#quota-{action}", Button).disabled
                assert "work" in rendered(page, "#quota-batch-scope")
                assert await pilot.click("#quota-default")
                await wait_for(pilot, lambda: page._config.default == "west")
                assert await pilot.click("#quota-toggle")
                await wait_for(pilot, lambda: not page._config.saved_switch)
                assert await pilot.click("#quota-settings")
                await wait_for(pilot, lambda: isinstance(app.screen, ChoiceDialog))
                app.screen.query_one("#quota-toggle-align").scroll_visible(animate=False)
                await pilot.pause()
                assert await pilot.click("#quota-toggle-align")
                await wait_for(pilot, lambda: cli.align_new_home(auto_state))
                assert await pilot.click("#quota-groups")
                app.screen.query_one(OptionList).highlighted = 1
                assert await pilot.click("#quota-group-choose")
                await wait_for(pilot, lambda: page._view.group == "alternate")
                assert "5h 95%" in rendered(page, "#quota-summary")
                assert page._selected_name() == "west"
            finally:
                released.set()
            await wait_for(pilot, lambda: app.deck_task is None)
            assert not page._rows["west"].in_scope
            assert "5h 95%" in rendered(page, "#quota-summary")
            assert "1/2" in rendered(page, "#quota-receipt")

    asyncio.run(run())
    assert queried == ["west", "north"]
    assert woken == [("work", "west")]


@pytest.mark.parametrize("row_result", [True, False])
def test_quota_cancel_preserves_completed_results(auto_state, monkeypatch, row_result):
    snapshot(auto_state, {"west": 20, "north": 40, "other": 5})
    monkeypatch.setattr(cli, "resolve_real_codex", lambda *args: "fixture")

    def refresh(binary, directory, names, *, stop, receipts=None):
        yield "west", quota.QuotaRefresh("可用", "可用", None, True)
        stop.wait(4)
        if row_result:
            yield "north", quota.QuotaRefresh("可用", "可用", "查询已中断，沿用当前标记", False)
            return
        raise quota.ProbeError("查询已中断")

    monkeypatch.setattr(quota, "refresh_quota", refresh)

    async def run():
        app = Harness(auto_state)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            assert await pilot.click("#quota-refresh")
            await wait_for(pilot, lambda: "额度查询 1/2" in rendered(app.quota_page, "#quota-receipt"))
            assert await pilot.click("#quota-stop")
            await wait_for(pilot, lambda: app.deck_task is None)
            receipt = rendered(app.quota_page, "#quota-receipt")
            assert "已停止" in receipt and "1/2" in receipt
            assert app.quota_page._receipt_state[1] == ""
            if row_result:
                table = app.quota_page.query_one(DataTable)
                assert str(table.get_row_at(0)[1]) == "可用"
                status = table.get_row_at(1)[1]
                assert str(status) == "查询已停止" and status.style == "dim"
                assert "60%" in str(table.get_row_at(1)[2])
            assert "5h 80%" in rendered(app.quota_page, "#quota-summary")
            assert quota.read_quota(directory=auto_state).batch_interrupted

    asyncio.run(run())

def test_create_home_independent_of_default_and_confirm_delete(auto_state, monkeypatch):
    monkeypatch.setattr(auto_homes, "codex_home_in_use", lambda *args, **kwargs: None)
    home = Path(os.environ["HOME"])
    (home / ".codex" / "auth.json").write_text("PRIVATE_TEST")
    write_auto_config(auto_state / "settings.json", {HOME_SETTING: "north"})

    async def run():
        app = Harness(auto_state)
        async with app.run_test(size=(80, 24)) as pilot:
            assert await pilot.click("#quota-create")
            assert isinstance(app.screen, CreateHomeDialog)
            assert not app.screen.query_one("#quota-create-default", Checkbox).value
            await pilot.press(*"south")
            assert await pilot.click("#quota-create-save")
            await wait_for(pilot, lambda: isinstance(app.screen, ChoiceDialog))
            assert "codex login" in app.screen.explanation
            assert "已自动加入 work" in app.screen.title_text
            assert not home.joinpath(".multicodex", "south", "auth.json").exists()
            assert cli.load_settings(auto_state)[HOME_SETTING] == "north"
            assert RotationState(auto_state).groups["work"] == ["west", "north", "south"]

            await pilot.press("escape")
            page = app.quota_page
            page.query_one(DataTable).move_cursor(row=2)
            await pilot.pause()
            assert await pilot.click("#quota-delete")
            await wait_for(pilot, lambda: isinstance(app.screen, ChoiceDialog))
            assert await pilot.click("#quota-purge")
            await pilot.pause()
            assert app.screen.has_class("tone-error")
            assert "受影响的轮换组 · work" in app.screen.explanation
            confirm = app.screen.query_one("#quota-confirm-delete", Button)
            assert confirm.disabled
            await pilot.press(*"west")
            assert confirm.disabled
            app.screen.query_one(Input).value = "south"
            await pilot.pause()
            assert await pilot.click("#quota-confirm-delete")
            await wait_for(pilot, lambda: app.deck_task is None)
            assert not home.joinpath(".multicodex", "south").exists()
            assert RotationState(auto_state).groups["work"] == ["west", "north"]

    asyncio.run(run())

def test_default_conflict_can_reconfirm_and_join_group(auto_state):
    write_auto_config(auto_state / "settings.json", {HOME_SETTING: "north"})

    async def run():
        app = Harness(auto_state)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            page = app.quota_page
            page.query_one(DataTable).move_cursor(row=3)
            await pilot.pause()
            assert await pilot.click("#quota-default")
            assert isinstance(app.screen, ChoiceDialog)
            write_auto_config(auto_state / "settings.json", {HOME_SETTING: "west"})
            assert await pilot.click("#quota-join-default")
            await wait_for(pilot, lambda: isinstance(app.screen, ChoiceDialog))
            assert "当前默认已变为 west" in app.screen.explanation
            assert await pilot.click("#quota-confirm-default")
            await wait_for(pilot, lambda: app.deck_task is None)
            assert cli.load_settings(auto_state)[HOME_SETTING] == "other"
            assert RotationState(auto_state).groups["work"] == ["west", "north", "other"]

    asyncio.run(run())

def test_group_edit_order_and_concurrent_change(auto_state):
    async def run():
        app = Harness(auto_state)
        async with app.run_test(size=(80, 28)) as pilot:
            await pilot.pause()
            assert await pilot.click("#quota-groups")
            assert isinstance(app.screen, GroupPicker)
            assert app.screen.query_one(OptionList).highlighted == 1
            assert await pilot.click("#quota-group-edit")
            assert isinstance(app.screen, GroupEditor)
            joined = app.screen.query_one("#quota-group-members", SelectionList)
            joined.highlighted = 1
            assert await pilot.click("#quota-up")
            assert app.screen.members == ["north", "west"]
            assert await pilot.click("#quota-undo")
            assert app.screen.members == ["west", "north"]
            others = app.screen.query_one("#quota-group-unjoined", SelectionList)
            others.select("other")
            assert await pilot.click("#quota-add")
            state = RotationState(auto_state)
            state.set_group("work", ["north", "west"], auto_join=False)
            assert await pilot.click("#quota-group-save")
            await wait_for(pilot, lambda: isinstance(app.screen, ChoiceDialog))
            assert "north → west · 自动加入 关" in app.screen.explanation
            assert "west → north → other · 自动加入 开" in app.screen.explanation
            assert await pilot.click("#quota-group-overwrite")
            await wait_for(pilot, lambda: app.deck_task is None)
            assert RotationState(auto_state).groups["work"] == ["west", "north", "other"]

    asyncio.run(run())

def test_rotation_switch_clear_marker_and_missing_group(auto_state, monkeypatch):
    state = RotationState(auto_state)
    state.mark_blocked("west", None)
    monkeypatch.setenv("CODEX_AUTO_ACCOUNT_SWITCH", "1")

    async def run():
        app = Harness(auto_state)
        async with app.run_test(size=(50, 26)) as pilot:
            await pilot.pause()
            page = app.quota_page
            assert page._view.group == "work"

            assert await pilot.click("#quota-clear")
            assert await pilot.click("#quota-confirm-clear")
            await wait_for(pilot, lambda: app.deck_task is None)
            assert "west" not in RotationState(auto_state).blocked

            assert await pilot.click("#quota-toggle")
            await wait_for(pilot, lambda: app.deck_task is None)
            assert cli.load_settings(auto_state)["CODEX_AUTO_ACCOUNT_SWITCH"] == "0"
            assert "环境覆盖仍生效" in rendered(page, "#quota-receipt")
            assert "自动轮换 未生效" in rendered(page, "#quota-config")
            assert "当前 Home 不在轮换组" in rendered(page, "#quota-config")

            RotationState(auto_state).delete_group("work")
            page.refresh_page()
            assert RotationState(auto_state).selected is None
            assert "全部 Home" in rendered(page, "#quota-summary")
            assert page._view.group not in page._groups

            monkeypatch.setenv("CODEX_AUTO_HOME_GROUP", "missing")
            page.refresh_page()
            assert "轮换组不存在" in rendered(page, "#quota-summary")
            assert page._view.group not in page._groups
            monkeypatch.delenv("CODEX_AUTO_HOME_GROUP")
            page.refresh_page()
            assert await pilot.click("#quota-groups")
            assert isinstance(app.screen, GroupPicker)
            await pilot.press("enter")
            await wait_for(pilot, lambda: app.deck_task is None)
            assert RotationState(auto_state).selected is None
            assert "全部 Home" in rendered(page, "#quota-summary")

    asyncio.run(run())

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


def test_multiple_running_homes_follow_sessions_during_probe(auto_state):
    snapshot(auto_state, {"west": 20, "north": 40, "other": 5})
    RotationState(auto_state).mark_blocked("west", int(time.time()) + 1800)

    async def run():
        app = Harness(auto_state)
        app.deck_active_homes = {auto_homes.home_path(name) for name in ("west", "other")}
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            page = app.quota_page
            table = page.query_one(DataTable)

            def names():
                return [str(table.get_row_at(i)[0]) for i in range(table.row_count)]

            assert names() == ["● west", "north", ".codex [默认]", "● other"]
            assert "bold" in str(table.get_row_at(3)[0].style)
            assert table.get_row_at(0)[1].style == page._semantic_style("red")
            assert table.get_row_at(0)[2].style == "dim"
            table.move_cursor(row=1)
            await pilot.pause()
            page._query_running = True
            app.deck_active_homes = {auto_homes.home_path("north")}
            page._poll_local()
            assert names() == ["west", "● north", ".codex [默认]", "other"]
            assert page._selected_name() == "north"
            assert "运行中" in rendered(page, "#quota-detail")
            page._query_running = False
            app.deck_active_homes.clear()
            page._poll_local()
            assert names() == ["west", "north", ".codex [默认]", "other"]
            assert "运行中" not in rendered(page, "#quota-detail")

    asyncio.run(run())


@pytest.mark.parametrize("running", [False, True])
@pytest.mark.parametrize("old_label", ["可用", "唤醒确认", "跳过唤醒"])
def test_new_rotation_marker_overrides_previous_query_progress(auto_state, old_label, running):
    from codexdeck_management.panel import RowProgress

    snapshot(auto_state, {"west": 10, "north": 30})

    async def run():
        app = Harness(auto_state)
        async with app.run_test(size=(110, 28)) as pilot:
            await pilot.pause()
            page = app.quota_page
            table = page.query_one(DataTable)
            page._query_running = running
            page._display_progress("west", RowProgress(old_label))
            page._display_progress("north", RowProgress("唤醒确认"))
            state = RotationState(auto_state)
            state.mark_blocked("west", int(time.time()) + 1800)
            page._poll_local()
            _, status, short, week = table.get_row_at(0)
            assert str(status).startswith("不可用")
            assert status.style == page._semantic_style("red")
            assert short.style == week.style == "dim"
            assert str(table.get_row_at(1)[1]) == "唤醒确认"
            assert "west" not in page._progress
            state.clear_block("west")
            page._poll_local()
            assert str(table.get_row_at(0)[1]) == "可用"

    asyncio.run(run())


@pytest.mark.parametrize("size", [(50, 20), (110, 32)])
def test_settings_toggle_alignment_across_home_creation(auto_state, monkeypatch, size):
    from codexdeck_management import home_alignment

    seen = []
    monkeypatch.setattr(cli, "resolve_real_codex", lambda *_: "/fixture")
    monkeypatch.setattr(home_alignment, "initialize", lambda *args: seen.append(args))

    async def run():
        app = Harness(auto_state)
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            assert not cli.align_new_home(auto_state)
            await pilot.press("i")
            assert isinstance(app.screen, ChoiceDialog)
            assert "新建 Home 自动补索引 · 关" in app.screen.explanation
            assert str(app.screen.query_one("#quota-toggle-align", Button).label) == "新建 Home 自动补索引：关"
            assert await pilot.click("#quota-toggle-align")
            await wait_for(pilot, lambda: app.deck_task is None)
            assert cli.align_new_home(auto_state)
            await pilot.press("n")
            await pilot.press(*"added")
            assert await pilot.click("#quota-create-save")
            await wait_for(pilot, lambda: isinstance(app.screen, ChoiceDialog))
            assert "会话索引已对齐" in app.screen.title_text
            assert len(seen) == 1 and seen[0][0].name.startswith(".creating-")
            await pilot.press("escape", "i")
            assert "新建 Home 自动补索引 · 开" in app.screen.explanation
            assert str(app.screen.query_one("#quota-toggle-align", Button).label) == "新建 Home 自动补索引：开"
            assert await pilot.click("#quota-toggle-align")
            await wait_for(pilot, lambda: app.deck_task is None)
            assert not cli.align_new_home(auto_state)

    asyncio.run(run())


def test_wake_confirmation_cancel_and_bilingual_modal(auto_state, monkeypatch):
    monkeypatch.setattr(cli, "resolve_real_codex", lambda *args: "fixture")
    calls = []
    monkeypatch.setattr(quota, "refresh_quota", lambda *args, **kwargs: calls.append("refresh") or iter(()))
    monkeypatch.setattr(quota, "wake_quota", lambda *args, **kwargs: calls.append("wake"))

    async def run():
        app = Harness(auto_state)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            await pilot.click("#quota-wake")
            assert isinstance(app.screen, ChoiceDialog)
            assert "hi" in app.screen.explanation and "5h" in app.screen.explanation
            await pilot.press("escape")
            await pilot.pause()
            assert not isinstance(app.screen, ChoiceDialog)
            assert calls == []

            app.language = "en"
            app.quota_page.apply_language("en")
            await pilot.pause()
            await pilot.press("W")
            assert isinstance(app.screen, ChoiceDialog)
            assert "hi" in app.screen.explanation and "5h" in app.screen.explanation
            await pilot.click("#quota-cancel")
            await pilot.pause()
            assert not isinstance(app.screen, ChoiceDialog)
            assert calls == []

            await pilot.press("r")
            assert not isinstance(app.screen, ChoiceDialog)
            await wait_for(pilot, lambda: app.deck_task is None)
            assert calls == ["refresh"]

    asyncio.run(run())


def test_auto_rotation_button_reflects_group_and_membership(auto_state):
    write_auto_config(auto_state / "settings.json", {HOME_SETTING: "west"})

    async def run():
        app = Harness(auto_state)
        async with app.run_test(size=(100, 28)) as pilot:
            await pilot.pause()
            page = app.quota_page
            toggle = page.query_one("#quota-toggle", Button)

            # Active: switch on, group selected, default Home in group
            assert str(toggle.label) == "自动轮换: 开 t"
            app.language = "en"
            page.apply_language("en")
            await pilot.pause()
            assert str(toggle.label) == "Auto: On t"

            # Default Home outside selected group -> inactive ("未入组" / "Out of group")
            write_auto_config(auto_state / "settings.json", {HOME_SETTING: "other"})
            page.refresh_page()
            await pilot.pause()
            assert str(toggle.label) == "Auto: Out of group t"
            assert all(b.region.right <= 100 for b in page.query(Button) if b.display)
            app.language = "zh"
            page.apply_language("zh")
            await pilot.pause()
            assert str(toggle.label) == "自动轮换: 未入组 t"

            # No group selected -> pending ("待选组" / "No group")
            RotationState(auto_state).select(None)
            page.refresh_page()
            await pilot.pause()
            assert str(toggle.label) == "自动轮换: 待选组 t"
            assert "自动轮换 未生效" in rendered(page, "#quota-config")
            app.language = "en"
            page.apply_language("en")
            await pilot.pause()
            assert str(toggle.label) == "Auto: No group t"

            # Switch off -> "关" / "Off"
            write_auto_config(auto_state / "settings.json", {HOME_SETTING: "other", panel_data.SWITCH: "0"})
            page.refresh_page()
            await pilot.pause()
            assert str(toggle.label) == "Auto: Off t"
            app.language = "zh"
            page.apply_language("zh")
            await pilot.pause()
            assert str(toggle.label) == "自动轮换: 关 t"

            # Compact 50x20 fits without overflow in both languages
            await pilot.resize_terminal(50, 20)
            RotationState(auto_state).select("work")
            write_auto_config(auto_state / "settings.json", {HOME_SETTING: "other", panel_data.SWITCH: "1"})
            page.refresh_page()
            await pilot.pause()
            assert str(toggle.label) == "轮换: 未入组 t"
            assert all(b.region.right <= 50 and b.region.bottom <= 20 for b in page.query(Button) if b.display)
            app.language = "en"
            page.apply_language("en")
            await pilot.pause()
            assert str(toggle.label) == "Auto: Out t"
            assert all(b.region.right <= 50 and b.region.bottom <= 20 for b in page.query(Button) if b.display)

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
            await pilot.click("#quota-up")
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


def test_stale_tilde_prefix_and_footer_refresh_on_query(auto_state):
    snapshot(auto_state, {"north": 10})
    RotationState(auto_state).mark_blocked("north", int(time.time()) + 3600)
    footer_updates: list[bool] = []

    class FooterHarness(Harness):
        def _update_shortcut_footer(self) -> None:
            footer_updates.append(self.quota_page._query_running)

    async def run():
        app = FooterHarness(auto_state)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            page = app.quota_page
            row = page._rows["north"]
            for bars in (True, False):
                page._show_bars = bars
                _, _, _, week = page._cells(row)
                assert "~90%" in str(week)
            assert "^K" in str(page.query_one("#quota-stop", Button).label)
            footer_updates.clear()
            page._query_running = True
            page._update_controls()
            page._query_running = False
            page._update_controls()
            assert footer_updates == [True, False]

    asyncio.run(run())
