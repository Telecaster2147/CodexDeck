import asyncio
from pathlib import Path
from unittest.mock import Mock

import pytest
from textual.app import App
from textual.widgets import Button, OptionList, Static

import codexdeck_management
from codexdeck_management import tasks
from codexdeck_management.maintenance import MaintenancePage
from codexdeck_management.panel_common import ChoiceDialog
from codexdeck_management.storage_panel import StoragePanel


class Harness(App):
    CSS_PATH = sorted(Path(codexdeck_management.__file__).parent.glob("*.tcss"))

    def compose(self):
        yield MaintenancePage()


@pytest.fixture
def backend(tmp_path, monkeypatch):
    backend = Mock()
    backend.analyze.return_value = dict(
        bytes=400, homes=2, categories={"logs": 400}, warnings=0, history=None, dedup=0,
        logs=[dict(home="first", bytes=100, status="busy"),
              dict(home="second", bytes=300, estimated_reclaim=200, status="ready", token="key")],
    )
    backend.reason.return_value = "Busy"
    backend.execute.return_value = dict(saved=120)
    monkeypatch.setattr(codexdeck_management, "storage_report", backend, raising=False)
    monkeypatch.setattr(tasks, "AUTO_DIR", tmp_path)
    return backend


async def wait_for(panel, pilot, state):
    for _ in range(60):
        if panel.state == state:
            await pilot.pause()
            return
        await pilot.pause(0.025)
    assert panel.state == state


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_storage_subtab_navigation_and_resize(lang, backend):
    async def run():
        app = Harness()
        app.language = lang
        async with app.run_test(size=(50, 20)) as pilot:
            page = app.query_one(MaintenancePage)
            panel = app.query_one(StoragePanel)
            assert not panel.display
            assert app.query_one("#maint-tab-storage").region.right <= 50
            assert await pilot.click("#maint-tab-storage")
            assert page.active_tab == "storage" and panel.display
            backend.analyze.assert_not_called()
            await pilot.press("r")
            await wait_for(panel, pilot, "ready")
            assert panel.query_one("#storage-review", Button).disabled
            assert panel.query_one(OptionList).region.bottom <= 20
            await pilot.resize_terminal(120, 30)
            await pilot.pause()
            assert panel.query_one("#storage-logs").region.x >= 50
            await pilot.press("escape")
            assert page.active_tab == "tools"
            await pilot.press("d")
            assert page.active_tab == "storage"
            backend.analyze.assert_called_once()
            backend.execute.assert_not_called()

    asyncio.run(run())


@pytest.mark.parametrize("changed", [True, False])
def test_storage_selection_and_confirmation(backend, changed):
    if changed:
        backend.execute.side_effect = RuntimeError("changed")
        backend.reason.return_value = "Rescan"

    async def run():
        app = Harness()
        async with app.run_test(size=(50, 20)) as pilot:
            panel = app.query_one(StoragePanel)
            await pilot.press("d")
            assert await pilot.click("#storage-scan")
            await wait_for(panel, pilot, "ready")
            panel.query_one(OptionList).focus()
            await pilot.press("enter")
            assert not isinstance(app.screen, ChoiceDialog)
            await pilot.press("down", "enter")
            assert isinstance(app.screen, ChoiceDialog)
            assert "second" in app.screen.explanation.plain
            await pilot.press("escape")
            backend.execute.assert_not_called()
            assert await pilot.click("#storage-review")
            assert await pilot.click("#storage-confirm")
            await wait_for(panel, pilot, "blocked" if changed else "done")
            backend.execute.assert_called_once_with("second", "key")
            status = str(panel.query_one("#storage-status", Static).content)
            assert ("Rescan" if changed else "120 B") in status
            assert panel.query_one("#storage-review", Button).disabled
            assert not panel.report

    asyncio.run(run())


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_keyboard_storage_rescan_and_compaction_keep_focus(backend, lang):
    async def run():
        app = Harness()
        app.language = lang
        async with app.run_test(size=(50, 20)) as pilot:
            panel = app.query_one(StoragePanel)
            await pilot.press("d", "r")
            for key, state in (("r", "ready"), ("enter", "done")):
                await wait_for(panel, pilot, "ready")
                assert app.focused.id == "storage-scan"
                await pilot.press("tab", "tab")
                assert app.focused.id == "storage-options"
                if key == "enter":
                    await pilot.press("down", "enter")
                    assert isinstance(app.screen, ChoiceDialog)
                    backend.execute.assert_not_called()
                    await pilot.press("tab")
                    assert app.focused.id == "storage-confirm"
                await pilot.press(key)
                await wait_for(panel, pilot, state)
                assert app.focused.id == "storage-scan"
            backend.execute.assert_called_once_with("second", "key")
            await pilot.press("escape")
            assert app.focused.id == "maintenance-home"

    asyncio.run(run())


def test_storage_cancel_scoped_to_maintenance(backend, tmp_path, monkeypatch):
    from codexdeck.models import MonitorSnapshot
    from test_dashboard import Engine, _setup_sandbox

    from codexdeck_management.dashboard import Dashboard

    _setup_sandbox(tmp_path, monkeypatch)

    def slow(stop):
        assert stop.wait(5)
        raise InterruptedError

    backend.analyze.side_effect = slow

    async def run():
        app = Dashboard(Engine(), MonitorSnapshot("", 2.0, []), sampling=False)
        async with app.run_test(size=(50, 20)) as pilot:
            await pilot.press("f4")
            await pilot.pause(0.25)
            panel = app.query_one(StoragePanel)
            await pilot.press("d", "r")
            task = tasks.current(app.query_one(MaintenancePage))
            assert task.cancellable and task.lane == "read"
            await pilot.press("f1", "ctrl+k")
            assert not task.stop.is_set()
            await pilot.press("f4", "ctrl+k")
            await wait_for(panel, pilot, "cancel")
            await pilot.press("escape")
            assert app.page == 4 and app.query_one(MaintenancePage).active_tab == "tools"
            backend.execute.assert_not_called()

    asyncio.run(run())
