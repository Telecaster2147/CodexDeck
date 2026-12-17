import asyncio
import fcntl
from pathlib import Path

import pytest
from rich.cells import cell_len
from textual.app import App, ComposeResult
from textual.widgets import Button, Checkbox, DataTable, Input, Select, Static

from codex_auto import config_sync
from codexdeck_management import tasks
from codexdeck_management.config_panel import ConfigPanel, ConfigSyncScreen
from codexdeck_management.maintenance import MaintenancePage
from codexdeck_management.panel_common import ChoiceDialog

_CSS_DIR = Path(__file__).parent.parent / "src/codexdeck_management"


class ConfigHarness(App):
    CSS_PATH = [_CSS_DIR / "config_panel.tcss", _CSS_DIR / "maintenance.tcss"]

    def __init__(self, lang: str = "zh") -> None:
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
        "HOME": tmp_path,
        "CODEX_AUTO_DIR": auto,
        "XDG_STATE_HOME": tmp_path / "state",
        "XDG_CONFIG_HOME": tmp_path / "config",
        "XDG_CACHE_HOME": tmp_path / "cache",
        "XDG_DATA_HOME": tmp_path / "data",
    }.items():
        monkeypatch.setenv(key, str(value))
    monkeypatch.setattr(tasks, "AUTO_DIR", auto)
    return auto, *paths


async def wait_status(container, pilot, expected: str) -> None:
    status = container.query_one("#config-status", Static)
    for _ in range(60):
        if expected in str(status.content):
            return
        await pilot.pause(0.025)
    assert expected in str(status.content)


def _select_field(panel: ConfigPanel, key: str) -> None:
    table = panel.query_one("#config-field-table", DataTable)
    assert panel._snapshot is not None
    for idx, row in enumerate(panel._snapshot.fields):
        if row.key == key:
            table.move_cursor(row=idx, animate=False)
            return
    raise AssertionError(f"Field {key!r} not found in table")


@pytest.mark.parametrize(
    ("lang", "tools_label", "config_label"),
    [("en", "Maintenance Tools", "Shared Config"), ("zh", "维护工具", "共享配置")],
)
def test_f4_subtab_embedded_switching_and_narrow_layout(
    config_homes, lang, tools_label, config_label
):
    _, primary, child = config_homes
    primary.write_text('model_reasoning_effort = "high"\n[tui]\nvim_mode_default = true\n')
    child.write_text('model_reasoning_effort = "low"\n[tui]\nvim_mode_default = false\n')

    async def run():
        app = ConfigHarness(lang)
        async with app.run_test(size=(50, 20)) as pilot:
            await pilot.pause()
            page = app.query_one(MaintenancePage)
            # Standalone floating card in Tab 1 is gone; top sub-tabs exist.
            assert not page.query("#maintenance-config-card")
            tab_tools = page.query_one("#maint-tab-tools", Button)
            tab_config = page.query_one("#maint-tab-config", Button)
            assert str(tab_tools.label) == tools_label
            assert str(tab_config.label) == config_label
            assert page.active_tab == "tools"
            assert not page.query_one("#maintenance-config-panel", ConfigPanel).display

            # Click Tab 2 -> embedded ConfigPanel opens inline (NO modal!)
            assert await pilot.click("#maint-tab-config")
            await pilot.pause()
            assert app.screen is app.default_screen
            assert page.active_tab == "config"
            panel = page.query_one("#maintenance-config-panel", ConfigPanel)
            assert panel.display
            assert panel.has_class("config-narrow") and panel.has_class("config-very-narrow")
            assert [
                panel.query_one(f"#config-group-{group}", Checkbox).value
                for group in ("ui", "presets", "keymap", "model", "agents")
            ] == [True, True, True, False, False]
            assert panel.query_one("#config-apply", Button).disabled

            # Verify zero horizontal overflow / button label clipping at 50x20
            action_row = panel.query_one("#config-action-row")
            for btn in action_row.query(Button):
                assert btn.region.right <= 50
                assert cell_len(str(btn.label)) <= btn.content_size.width

            # Escape returns cleanly to Tab 1
            await pilot.press("escape")
            await pilot.pause()
            assert page.active_tab == "tools"
            assert not panel.display

            # 'c' toggles directly to Tab 2 and back to Tab 1
            await pilot.press("c")
            await pilot.pause()
            assert page.active_tab == "config" and panel.display
            await pilot.press("c")
            await pilot.pause()
            assert page.active_tab == "tools" and not panel.display

    asyncio.run(run())


def test_live_values_preset_masking_and_explicit_reveal(config_homes):
    _, primary, child = config_homes
    secret_prompt = "Super secret private prompt body"
    primary.write_text(
        'model_reasoning_effort = "high"\n'
        '[tui.presets.0]\n'
        'label = "Daily"\n'
        f'input = "{secret_prompt}"\n'
    )
    child.write_text('model_reasoning_effort = "medium"\n')

    async def run():
        app = ConfigHarness("en")
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.click("#maint-tab-config")
            await pilot.pause()
            panel = app.query_one("#maintenance-config-panel", ConfigPanel)
            assert panel.has_class("config-wide")
            left = panel.query_one("#config-left-pane")
            right = panel.query_one("#config-right-pane")
            assert left.region.x < right.region.x

            # Inspect model_reasoning_effort -> shows per-Home actual values & conflict dropdown values
            _select_field(panel, "model_reasoning_effort")
            await pilot.pause()
            homes_text = str(panel.query_one("#config-field-homes", Static).content)
            assert ".codex: high" in homes_text
            assert "work: medium" in homes_text
            assert panel.query_one("#config-conflict-section").display
            conflict_select = panel.query_one("#config-conflict-select", Select)
            conflict_select.focus()
            await pilot.press("enter")
            overlay = conflict_select.query_one("SelectOverlay")
            opt1 = str(overlay.get_option_at_index(1).prompt)
            opt2 = str(overlay.get_option_at_index(2).prompt)
            assert ".codex · high" in opt1
            assert "work · medium" in opt2
            await pilot.press("escape")
            await pilot.pause()

            # Inspect tui.presets.0 -> masked by default everywhere
            _select_field(panel, "tui.presets.0")
            await pilot.pause()
            homes_text = str(panel.query_one("#config-field-homes", Static).content)
            assert "masked" in homes_text
            assert "Daily" in homes_text
            assert secret_prompt not in homes_text
            reveal_btn = panel.query_one("#config-reveal-preset", Button)
            assert reveal_btn.is_on_screen
            assert str(reveal_btn.label) == "Reveal preset"

            # Explicit reveal shows prompt in memory only
            await pilot.click("#config-reveal-preset")
            await pilot.pause()
            homes_text = str(panel.query_one("#config-field-homes", Static).content)
            assert secret_prompt in homes_text
            assert str(reveal_btn.label) == "Hide preset"

            # Moving to another field automatically re-masks preset
            _select_field(panel, "model_reasoning_effort")
            await pilot.pause()
            _select_field(panel, "tui.presets.0")
            await pilot.pause()
            homes_text = str(panel.query_one("#config-field-homes", Static).content)
            assert secret_prompt not in homes_text
            assert "masked" in homes_text

    asyncio.run(run())


def test_direct_edit_all_kinds_clear_and_baseline_convergence(config_homes):
    auto, primary, child = config_homes
    primary.write_text('model_reasoning_effort = "high"\n[tui]\nvim_mode_default = true\n')
    child.write_text('model_reasoning_effort = "low"\n[tui]\nvim_mode_default = false\n')

    async def run():
        app = ConfigHarness("en")
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.click("#maint-tab-config")
            await pilot.pause()
            panel = app.query_one("#maintenance-config-panel", ConfigPanel)

            # 1. Enum edit across ALL managed Homes (model_reasoning_effort -> xhigh)
            _select_field(panel, "model_reasoning_effort")
            await pilot.pause()
            edit_select = panel.query_one("#config-edit-select", Select)
            assert edit_select.display and not panel.query_one("#config-edit-input").display
            edit_select.value = "xhigh"
            await pilot.pause()
            await pilot.click("#config-edit-preview")
            await wait_status(panel, pilot, "Review edit diff")
            diff_text = str(panel.query_one("#config-edit-preview-box", Static).content)
            assert ".codex: high → xhigh" in diff_text
            assert "work: low → xhigh" in diff_text
            assert not panel.query_one("#config-edit-apply", Button).disabled
            await pilot.click("#config-edit-apply")
            await wait_status(panel, pilot, "Config updated")
            assert 'model_reasoning_effort = "xhigh"' in primary.read_text()
            assert 'model_reasoning_effort = "xhigh"' in child.read_text()
            # Baseline converged: config_sync.preview sees 0 conflicts and 0 changes for model!
            plan = config_sync.preview(auto, ("model",))
            assert not plan.conflicts and not any(plan.changes.values())

            # 2. Bool edit for a single Home (tui.vim_mode_default -> true on work only)
            _select_field(panel, "tui.vim_mode_default")
            await pilot.pause()
            panel.query_one("#config-edit-target", Select).value = "work"
            await pilot.pause()
            panel.query_one("#config-edit-select", Select).value = "true"
            await pilot.pause()
            await pilot.click("#config-edit-preview")
            await wait_status(panel, pilot, "Review edit diff")
            diff_text = str(panel.query_one("#config-edit-preview-box", Static).content)
            assert "work: false → true" in diff_text
            assert ".codex:" not in diff_text
            await pilot.click("#config-edit-apply")
            await wait_status(panel, pilot, "Config updated")
            assert "vim_mode_default = true" in child.read_text()

            # 3. Int edit with validation error then valid write (agents.max_threads -> 8)
            _select_field(panel, "agents.max_threads")
            await pilot.pause()
            panel.query_one("#config-edit-target", Select).value = "__all__"
            await pilot.pause()
            inp = panel.query_one("#config-edit-input", Input)
            assert inp.display
            inp.value = "not-a-number"
            await pilot.click("#config-edit-preview")
            await pilot.pause(0.25)
            assert panel.query_one("#config-status", Static).has_class("status-error")
            assert "not-a-number" not in str(panel.query_one("#config-status", Static).content)
            assert panel.query_one("#config-edit-apply", Button).disabled

            inp.value = "8"
            await pilot.click("#config-edit-preview")
            await wait_status(panel, pilot, "Review edit diff")
            await pilot.click("#config-edit-apply")
            await wait_status(panel, pilot, "Config updated")
            assert "max_threads = 8" in primary.read_text()
            assert "max_threads = 8" in child.read_text()

            # 4. Identifier edit + Clear / Unset flow (tui.theme)
            _select_field(panel, "tui.theme")
            await pilot.pause()
            inp.value = "nord-dark"
            await pilot.click("#config-edit-preview")
            await wait_status(panel, pilot, "Review edit diff")
            await pilot.click("#config-edit-apply")
            await wait_status(panel, pilot, "Config updated")
            assert 'theme = "nord-dark"' in primary.read_text()

            await pilot.click("#config-edit-clear")
            await wait_status(panel, pilot, "Review edit diff")
            diff_text = str(panel.query_one("#config-edit-preview-box", Static).content)
            assert "nord-dark → (unset)" in diff_text
            await pilot.click("#config-edit-apply")
            await wait_status(panel, pilot, "Config updated")
            assert "nord-dark" not in primary.read_text()
            assert "nord-dark" not in child.read_text()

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
