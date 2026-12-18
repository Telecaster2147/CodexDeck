import asyncio

from test_panel import Harness, rendered, snapshot, wait_for
from test_panel import auto_state as auto_state
from textual.widgets import Button

from codex_auto import cli, quota
from codex_auto.rotation import RotationState
from codexdeck_management.views.panel_tabs import GroupTab


def test_tab_scope_and_activation_are_independent(auto_state, monkeypatch):
    RotationState(auto_state).set_group("side", ["other", "north"])
    snapshot(auto_state, {"west": 10, "north": 50, "other": 20})
    probes = []

    def refresh(binary, directory, names, *, stop, receipts=None):
        probes.append(names)
        for name in names:
            yield name, quota.QuotaRefresh("可用", "可用", None, False)

    monkeypatch.setattr(cli, "resolve_real_codex", lambda *_: "fixture")
    monkeypatch.setattr(quota, "refresh_quota", refresh)

    async def run():
        app = Harness(auto_state)
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            page = app.quota_page
            all_tab, side, work = page.query(GroupTab)
            assert "★ work" in str(work.label)
            assert await pilot.click(side)
            await pilot.pause()
            assert page._view.group == "side"
            assert page._view.short.remaining == 130
            assert "work" in rendered(page, "#quota-config")
            assert not probes and RotationState(auto_state).selected == "work"
            await pilot.press("r")
            await wait_for(pilot, lambda: app.deck_task is None)
            assert probes == [["other", "north"]]
            assert await pilot.click(all_tab)
            await pilot.pause()
            assert page._view.group is None and page._view.short.remaining == 220
            assert page.query_one("#quota-activate", Button).disabled
            assert not page.query_one("#quota-activate", Button).display
            assert not page.query_one("#quota-edit", Button).display
            await pilot.press("r")
            await wait_for(pilot, lambda: app.deck_task is None)
            assert sorted(probes[-1]) == [".codex", "north", "other", "west"]
            await pilot.press("full_stop")
            await pilot.pause()
            assert page._view.group == "side"
            assert page.query_one("#quota-activate", Button).display
            assert page.query_one("#quota-edit", Button).display
            assert await pilot.click("#quota-activate")
            await wait_for(pilot, lambda: app.deck_task is None)
            assert RotationState(auto_state).selected == "side"
            assert "★ side" in str(side.label)
            assert not page.query_one("#quota-activate", Button).display

    asyncio.run(run())


def test_wake_confirmation_rejects_changed_scope(auto_state, monkeypatch):
    probes = []
    monkeypatch.setattr(quota, "refresh_quota", lambda *a, **kw: probes.append(a))

    async def run():
        app = Harness(auto_state)
        async with app.run_test(size=(100, 26)) as pilot:
            await pilot.pause()
            await pilot.press("W")
            assert "work" in app.screen.explanation
            RotationState(auto_state).set_group("work", ["west", "other"])
            assert await pilot.click("#quota-confirm-wake")
            await pilot.pause()
            assert not probes
            assert "范围已变化" in rendered(app.quota_page, "#quota-receipt")

    asyncio.run(run())


def test_overflow_menu_browses_without_persisting(auto_state):
    state = RotationState(auto_state)
    for i in range(6):
        state.set_group(f"team-{i}", ["north"])

    async def run():
        app = Harness(auto_state)
        async with app.run_test(size=(50, 20)) as pilot:
            await pilot.pause()
            assert await pilot.click("#quota-more-tabs")
            await pilot.press("down", "enter")
            assert app.quota_page._view.group == "team-0"
            assert RotationState(auto_state).selected == "work"

    asyncio.run(run())
