import asyncio
import fcntl
from pathlib import Path

import pytest
from rich.cells import cell_len
from textual.app import App, ComposeResult
from textual.widgets import Button, Checkbox, Select, Static

from codex_auto import config_sync
from codexdeck_management import tasks
from codexdeck_management.config_panel import ConfigSyncScreen
from codexdeck_management.maintenance import MaintenancePage
from codexdeck_management.panel_common import ChoiceDialog


class ConfigHarness(App):
    CSS_PATH = Path(__file__).parent.parent / "src/codexdeck_management/maintenance.tcss"

    def __init__(self, lang):
        super().__init__()
        self.language = lang

    def compose(self) -> ComposeResult:
        yield MaintenancePage()


@pytest.fixture
def config_homes(tmp_path, monkeypatch):
    auto = tmp_path / "auto"
    paths = tmp_path / ".codex/config.toml", tmp_path / ".multicodex/work/config.toml"
    for path in paths:
        path.parent.mkdir(parents=True)
    for key, value in {
        "HOME": tmp_path, "CODEX_AUTO_DIR": auto, "XDG_STATE_HOME": tmp_path / "state",
        "XDG_CONFIG_HOME": tmp_path / "config", "XDG_CACHE_HOME": tmp_path / "cache",
        "XDG_DATA_HOME": tmp_path / "data",
    }.items():
        monkeypatch.setenv(key, str(value))
    monkeypatch.setattr(tasks, "AUTO_DIR", auto)
    return auto, *paths


async def wait_status(screen, pilot, expected):
    status = screen.query_one("#config-status", Static)
    for _ in range(40):
        if expected in str(status.content):
            return
        await pilot.pause(0.025)
    assert expected in str(status.content)


@pytest.mark.parametrize(("lang", "label"), [("en", "Config Sync"), ("zh", "配置同步")])
def test_f4_button_and_narrow_layout(config_homes, lang, label):
    async def run():
        app = ConfigHarness(lang)
        async with app.run_test(size=(50, 20)) as pilot:
            entry = app.query_one("#maintenance-config", Button)
            assert str(entry.label) == label
            assert await pilot.click("#maintenance-config")
            assert isinstance(screen := app.screen, ConfigSyncScreen)
            assert str(screen.query_one("#config-title", Static).content) == label
            assert [screen.query_one(f"#config-group-{group}", Checkbox).value
                    for group in ("ui", "presets", "keymap", "model", "agents")
                    ] == [True, True, True, False, False]
            assert screen.query_one("#config-apply", Button).disabled
            assert screen.query_one("#config-body").region.height >= 4
            footer = screen.query_one("#config-actions")
            for button in footer.query(Button):
                assert button.region in footer.region
                assert cell_len(str(button.label)) <= button.content_size.width
            await pilot.press("escape")
            assert isinstance(app.query_one(MaintenancePage), MaintenancePage)
            assert not isinstance(app.screen, ConfigSyncScreen)

    asyncio.run(run())


def test_preview_apply_conflicts_and_live_recheck(config_homes):
    auto, primary, child = config_homes
    primary.write_text('[tui]\ntheme = "private-theme"\n')
    child.write_text('# retain this comment\n[tui]\ntheme = "private-theme"\n')
    baseline = config_sync.preview(auto, ("ui",))
    assert baseline.baseline_changed and not baseline.changes

    async def run():
        app = ConfigHarness("en")
        async with app.run_test(size=(50, 20)) as pilot:
            await pilot.click("#maintenance-config")
            screen = app.screen
            apply = screen.query_one("#config-apply", Button)
            await pilot.click("#config-preview")
            await wait_status(screen, pilot, "Review the sync preview.")
            assert not apply.disabled
            assert "Record sync baseline" in str(screen.query_one("#config-summary", Static).content)
            assert config_sync.preview(auto, ("ui",)).baseline_changed
            await pilot.click("#config-apply")
            await wait_status(screen, pilot, "Reviewed changes synced.")
            assert not config_sync.preview(auto, ("ui",)).baseline_changed

            primary.write_text('[tui]\nraw_output_mode = false\n')
            child.write_text('# retain this comment\n[tui]\ntheme = "other-private-theme"\n')
            await pilot.click("#config-preview")
            await wait_status(screen, pilot, "Review the sync preview.")
            assert not apply.disabled  # The unrelated update can be applied.
            summary = screen.query_one("#config-summary", Static)
            assert "Unresolved fields are skipped." in str(summary.content)
            assert "other-private-theme" not in str(summary.content)
            assert str(primary) not in str(summary.content)

            source = screen.query_one("#config-source-0", Select)
            source.focus()
            await pilot.press("enter")
            assert ".codex · Delete" in str(source.query_one("SelectOverlay").get_option_at_index(1).prompt)
            await pilot.press("down", "enter")
            assert source.value == ".codex"
            assert apply.disabled
            await pilot.click("#config-preview")
            await wait_status(screen, pilot, "Review the sync preview.")
            assert "Delete · tui.theme ← .codex" in str(summary.content)
            assert "other-private-theme" in child.read_text()

            child.write_text('# edited since preview\n[tui]\ntheme = "other-private-theme"\n')
            await pilot.click("#config-apply")
            await wait_status(screen, pilot, "Operation incomplete.")
            assert "other-private-theme" in child.read_text()
            assert apply.disabled
            await pilot.click("#config-preview")
            await wait_status(screen, pilot, "Review the sync preview.")
            await pilot.click("#config-apply")
            await wait_status(screen, pilot, "Reviewed changes synced.")
            assert child.read_text() == "# edited since preview\n[tui]\nraw_output_mode = false\n"

    asyncio.run(run())


def test_auto_preferences_require_confirmation_and_task_lock(config_homes):
    auto, primary, child = config_homes
    initial = '[tui]\ntheme = "private-theme"\n'
    primary.write_text(initial)

    async def run():
        app = ConfigHarness("en")
        async with app.run_test(size=(50, 20)) as pilot:
            await pilot.click("#maintenance-config")
            screen = app.screen
            screen.query_one("#config-group-model", Checkbox).value = True
            screen.query_one("#config-auto", Checkbox).value = True
            await pilot.click("#config-save")
            assert isinstance(app.screen, ChoiceDialog)
            notice = str(app.screen.query_one(".quota-dialog-detail", Static).content)
            assert "all managed Homes" in notice and "private prompts" in notice
            await pilot.press("escape")
            assert not config_sync.preferences(auto)[0]

            auto.mkdir(exist_ok=True)
            with (auto / "deck-task.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                await pilot.click("#config-save")
                await pilot.click("#config-enable")
                await wait_status(screen, pilot, "Operation incomplete.")
                assert not config_sync.preferences(auto)[0]

            await pilot.click("#config-save")
            await pilot.click("#config-enable")
            await wait_status(screen, pilot, "Preferences saved.")
            assert config_sync.preferences(auto) == (True, ("ui", "presets", "keymap", "model"))
            assert primary.read_text() == initial and not child.exists()
            await pilot.press("escape")
            await pilot.click("#maintenance-config")
            assert app.screen.query_one("#config-auto", Checkbox).value
            assert app.screen.query_one("#config-group-model", Checkbox).value
            app.screen.query_one("#config-group-agents", Checkbox).value = True
            await pilot.click("#config-save")
            assert isinstance(app.screen, ChoiceDialog)
            await pilot.press("escape")
            assert config_sync.preferences(auto) == (True, ("ui", "presets", "keymap", "model"))

    asyncio.run(run())


def test_config_panel_empty_groups_stale_status_autoscroll_and_monochrome(config_homes):
    _, primary, child = config_homes
    primary.write_text('[tui]\ntheme = "alpha"\nraw_output_mode = false\n')
    child.write_text('[tui]\ntheme = "beta"\nraw_output_mode = true\n')

    async def run():
        app = ConfigHarness("en")
        async with app.run_test(size=(50, 20)) as pilot:
            app.default_screen.add_class("monochrome")
            await pilot.press("c")
            await pilot.pause()
            assert isinstance(screen := app.screen, ConfigSyncScreen)
            assert screen.has_class("monochrome")
            assert "(Esc)" in str(screen.query_one("#config-close", Button).label)
            footer = screen.query_one("#config-actions")
            assert screen.query_one("#config-apply", Button).region.right == footer.content_region.right
            assert screen.query_one("#config-close", Button).region.right == footer.content_region.right

            # Changing groups before preview does not show "Preview again to continue."
            screen.query_one("#config-group-model", Checkbox).value = True
            await pilot.pause()
            status = screen.query_one("#config-status", Static)
            assert "Select categories, then preview." in str(status.content)

            # Unchecking all categories shows explicit empty-group status, not refresh
            for group in ("ui", "presets", "keymap", "model", "agents"):
                screen.query_one(f"#config-group-{group}", Checkbox).value = False
            await pilot.pause()
            assert "Select at least one category." in str(status.content)
            assert status.has_class("status-warning")
            assert screen.query_one("#config-preview", Button).disabled

            screen.query_one("#config-group-ui", Checkbox).value = True
            await pilot.pause()
            assert "Select categories, then preview." in str(status.content)

            # Preview auto-scrolls summary into view on 50x20
            await pilot.click("#config-preview")
            await wait_status(screen, pilot, "Review the sync preview.")
            await pilot.pause()
            body = screen.query_one("#config-body")
            summary = screen.query_one("#config-summary", Static)
            assert body.scroll_y > 0
            assert body.content_region.y <= summary.region.y < body.content_region.bottom

            # Selecting a conflict source marks summary stale and shows resolved ✓ indicator
            source = screen.query_one("#config-source-0", Select)
            label = screen.query_one("#config-conflict-label-0", Static)
            assert not label.has_class("resolved")
            source.value = ".codex"
            await pilot.pause()
            assert summary.has_class("stale")
            assert status.has_class("status-warning")
            assert label.has_class("resolved")
            assert "✓" in str(label.content)

            # Re-preview clears stale state and preserves resolved indicator
            await pilot.click("#config-preview")
            await wait_status(screen, pilot, "Review the sync preview.")
            assert not summary.has_class("stale")
            assert screen.query_one("#config-conflict-label-0", Static).has_class("resolved")

    asyncio.run(run())
