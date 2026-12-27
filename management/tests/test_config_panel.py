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
    if key not in table.rows:
        show_unset = panel.query_one("#config-show-unset", Checkbox)
        if not show_unset.value:
            show_unset.value = True
    assert key in table.rows, f"Field {key!r} not found in table"
    table.move_cursor(row=table.get_row_index(key), animate=False)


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

            # Enable Model category so model_reasoning_effort appears in the filtered table
            await pilot.click("#config-group-model")
            await pilot.pause()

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
            assert "hidden" in homes_text
            assert "Daily" in homes_text
            assert secret_prompt not in homes_text
            reveal_btn = panel.query_one("#config-reveal-preset", Button)
            assert reveal_btn.is_on_screen
            assert str(reveal_btn.label) == "Show body"

            # Explicit reveal shows prompt in memory only
            await pilot.click("#config-reveal-preset")
            await pilot.pause()
            homes_text = str(panel.query_one("#config-field-homes", Static).content)
            assert secret_prompt in homes_text
            assert str(reveal_btn.label) == "Hide body"

            # Partial preset exposes source-sync controls without breaking batch preview
            assert panel.query_one("#config-conflict-section").display
            panel.query_one("#config-conflict-select", Select).value = ".codex"
            await pilot.pause()
            await pilot.click("#config-preview")
            await wait_status(panel, pilot, "Review the batch sync preview.")
            assert not panel.query_one("#config-status", Static).has_class("status-error")
            sync_btn = panel.query_one("#config-sync-from-source", Button)
            assert not sync_btn.disabled
            await pilot.click("#config-sync-from-source")
            await wait_status(panel, pilot, "Review single-field diff")
            assert not panel.query_one("#config-edit-apply", Button).disabled
            await pilot.click("#config-edit-apply")
            await wait_status(panel, pilot, "Config updated")
            assert secret_prompt in child.read_text()

            # Moving to another field automatically re-masks preset
            _select_field(panel, "model_reasoning_effort")
            await pilot.pause()
            _select_field(panel, "tui.presets.0")
            await pilot.pause()
            homes_text = str(panel.query_one("#config-field-homes", Static).content)
            assert secret_prompt not in homes_text
            assert "hidden" in homes_text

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
            # Enable Model and Agents categories to show their fields in the filtered table
            await pilot.click("#config-group-model")
            await pilot.click("#config-group-agents")
            await pilot.pause()

            # 1. Enum edit across ALL managed Homes (model_reasoning_effort -> xhigh)
            _select_field(panel, "model_reasoning_effort")
            await pilot.pause()
            edit_select = panel.query_one("#config-edit-select", Select)
            assert edit_select.display and not panel.query_one("#config-edit-input").display
            edit_select.value = "xhigh"
            await pilot.pause()
            await pilot.click("#config-edit-preview")
            await wait_status(panel, pilot, "Review single-field diff")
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
            await wait_status(panel, pilot, "Review single-field diff")
            diff_text = str(panel.query_one("#config-edit-preview-box", Static).content)
            assert "work: false → true" in diff_text
            assert ".codex:" not in diff_text
            await pilot.click("#config-edit-apply")
            await wait_status(panel, pilot, "Config updated")
            assert "vim_mode_default = true" in child.read_text()

            # 3. Int edit with validation error then valid write (agents.max_threads -> 8)
            await pilot.click("#config-show-unset")
            await pilot.pause()
            _select_field(panel, "agents.max_threads")
            await pilot.pause()
            panel.query_one("#config-edit-target", Select).value = "__all__"
            await pilot.pause()
            inp = panel.query_one("#config-edit-input", Input)
            assert inp.display
            assert inp.placeholder and inp.placeholder != str(
                panel.query_one("#config-edit-hint", Static).content
            )
            inp.value = "not-a-number"
            await pilot.click("#config-edit-preview")
            await pilot.pause(0.25)
            assert panel.query_one("#config-status", Static).has_class("status-error")
            assert "not-a-number" not in str(panel.query_one("#config-status", Static).content)
            assert panel.query_one("#config-edit-apply", Button).disabled

            inp.value = "8"
            await pilot.click("#config-edit-preview")
            await wait_status(panel, pilot, "Review single-field diff")
            await pilot.click("#config-edit-apply")
            await wait_status(panel, pilot, "Config updated")
            assert "max_threads = 8" in primary.read_text()
            assert "max_threads = 8" in child.read_text()

            # 4. Identifier edit + Clear / Unset flow (tui.theme)
            _select_field(panel, "tui.theme")
            await pilot.pause()
            inp.value = "nord-dark"
            await pilot.click("#config-edit-preview")
            await wait_status(panel, pilot, "Review single-field diff")
            await pilot.click("#config-edit-apply")
            await wait_status(panel, pilot, "Config updated")
            assert 'theme = "nord-dark"' in primary.read_text()

            await pilot.click("#config-edit-clear")
            await wait_status(panel, pilot, "Review single-field diff")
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
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.click("#maint-tab-config")
            await pilot.pause()
            panel = app.query_one("#maintenance-config-panel", ConfigPanel)
            apply = panel.query_one("#config-apply", Button)

            await pilot.click("#config-preview")
            await wait_status(panel, pilot, "Review the batch sync preview.")
            assert not apply.disabled
            assert "Will update sync baseline" in str(
                panel.query_one("#config-sync-preview", Static).content
            )
            await pilot.click("#config-apply")
            await wait_status(panel, pilot, "Reviewed batch changes synced.")
            assert not config_sync.preview(auto, ("ui",)).baseline_changed

            # Create conflict on tui.theme (deleted in .codex, modified in work) + unrelated change
            primary.write_text('[tui]\nraw_output_mode = false\n')
            child.write_text('# retain this comment\n[tui]\ntheme = "other-private-theme"\n')
            await pilot.click("#config-preview")
            await wait_status(panel, pilot, "Review the batch sync preview.")
            assert not apply.disabled  # Unrelated raw_output_mode can be applied
            summary = panel.query_one("#config-sync-preview", Static)
            assert "Unresolved conflicts" in str(summary.content)
            assert str(primary) not in str(summary.content)

            # Select conflicted field tui.theme -> dropdown shows Delete & actual value
            _select_field(panel, "tui.theme")
            await pilot.pause()
            source = panel.query_one("#config-conflict-select", Select)
            source.focus()
            await pilot.press("enter")
            overlay = source.query_one("SelectOverlay")
            assert ".codex · Delete" in str(overlay.get_option_at_index(1).prompt)
            assert "work · other-private-theme" in str(overlay.get_option_at_index(2).prompt)
            await pilot.press("down", "enter")
            await pilot.pause()
            assert source.value == ".codex"
            assert apply.disabled
            assert panel.query_one("#config-conflict-label", Static).has_class("resolved")
            assert "✓" in str(panel.query_one("#config-conflict-label", Static).content)
            assert summary.has_class("stale")

            await pilot.click("#config-preview")
            await wait_status(panel, pilot, "Review the batch sync preview.")
            assert not summary.has_class("stale")
            assert "tui.theme" in str(summary.content) and "← .codex" in str(summary.content)
            assert "other-private-theme" in child.read_text()

            # Drift between preview and apply is rejected cleanly
            child.write_text('# edited since preview\n[tui]\ntheme = "other-private-theme"\n')
            await pilot.click("#config-apply")
            await wait_status(panel, pilot, "Operation incomplete.")
            assert "other-private-theme" in child.read_text()
            assert apply.disabled

            await pilot.click("#config-preview")
            await wait_status(panel, pilot, "Review the batch sync preview.")
            await pilot.click("#config-apply")
            await wait_status(panel, pilot, "Reviewed batch changes synced.")
            assert child.read_text() == "# edited since preview\n[tui]\nraw_output_mode = false\n"

    asyncio.run(run())


def test_auto_preferences_require_confirmation_and_task_lock(config_homes):
    auto, primary, child = config_homes
    initial = '[tui]\ntheme = "private-theme"\n'
    primary.write_text(initial)

    async def run():
        app = ConfigHarness("en")
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.click("#maint-tab-config")
            await pilot.pause()
            panel = app.query_one("#maintenance-config-panel", ConfigPanel)
            panel.query_one("#config-group-model", Checkbox).value = True
            panel.query_one("#config-auto", Checkbox).value = True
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
                await wait_status(panel, pilot, "Operation incomplete.")
                assert not config_sync.preferences(auto)[0]

            await pilot.click("#config-save")
            await pilot.click("#config-enable")
            await wait_status(panel, pilot, "Auto-sync settings saved.")
            assert config_sync.preferences(auto) == (True, ("ui", "presets", "keymap", "model"))
            assert primary.read_text() == initial and not child.exists()

            # Expanding auto-sync scope requires re-confirmation
            panel.query_one("#config-group-agents", Checkbox).value = True
            await pilot.click("#config-save")
            assert isinstance(app.screen, ChoiceDialog)
            await pilot.press("escape")
            assert config_sync.preferences(auto) == (True, ("ui", "presets", "keymap", "model"))

    asyncio.run(run())


def test_empty_groups_bilingual_switch_narrow_autoscroll_and_compat_modal(config_homes):
    auto, primary, child = config_homes
    primary.write_text('[tui]\ntheme = "alpha"\nraw_output_mode = false\n')
    child.write_text('[tui]\ntheme = "beta"\nraw_output_mode = true\n')

    async def run():
        app = ConfigHarness("en")
        async with app.run_test(size=(50, 20)) as pilot:
            app.default_screen.add_class("monochrome")
            await pilot.press("c")
            await pilot.pause()
            page = app.query_one(MaintenancePage)
            panel = page.query_one("#maintenance-config-panel", ConfigPanel)
            assert page.active_tab == "config" and panel.display

            # Unchecking all categories shows explicit empty-group status
            for group in ("ui", "presets", "keymap", "model", "agents"):
                panel.query_one(f"#config-group-{group}", Checkbox).value = False
            await pilot.pause()
            status = panel.query_one("#config-status", Static)
            assert "Select at least one category." in str(status.content)
            assert status.has_class("status-warning")
            assert panel.query_one("#config-preview", Button).disabled

            # Live bilingual switch zh <-> en while on Tab 2
            app.language = "zh"
            page.apply_language("zh")
            await pilot.pause()
            assert "请至少选择一个同步类别。" in str(status.content)
            assert str(page.query_one("#maint-tab-config", Button).label) == "共享配置"
            assert str(panel.query_one("#config-preview", Button).label) == "批量预览同步"
            assert str(panel.query_one("#config-apply", Button).label) == "确认批量同步"
            assert str(panel.query_one("#config-save", Button).label) == "保存自动同步设置"
            assert str(panel.query_one("#config-edit-title", Static).content) == "单字段变更预览"

            app.language = "en"
            page.apply_language("en")
            await pilot.pause()
            panel.query_one("#config-group-ui", Checkbox).value = True
            await pilot.pause()

            # Preview auto-scrolls sync preview into view on 50x20
            await pilot.click("#config-preview")
            await wait_status(panel, pilot, "Review the batch sync preview.")
            await pilot.pause()
            shell = panel.query_one("#config-scroll-shell")
            preview_sec = panel.query_one("#config-sync-preview-section")
            assert shell.scroll_y > 0
            assert shell.content_region.y <= preview_sec.region.y < shell.content_region.bottom

            # Thin ConfigSyncScreen compatibility wrapper still works if pushed directly
            app.push_screen(ConfigSyncScreen(auto, "en"))
            await pilot.pause()
            assert isinstance(app.screen, ConfigSyncScreen)
            assert app.screen.has_class("monochrome")
            assert app.screen.query_one(ConfigPanel).is_mounted
            await pilot.press("escape")
            await pilot.pause()
            assert app.screen is app.default_screen

    asyncio.run(run())


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_config_priority_sort_show_unset_readable_names_and_next_conflict_geometry(
    config_homes, lang
):
    _, primary, child = config_homes
    primary.write_text(
        'model = "gpt-5"\n'
        'model_reasoning_effort = "high"\n'
        '[tui]\n'
        'theme = "alpha"\n'
        'raw_output_mode = true\n'
        'vim_mode_default = true\n'
    )
    child.write_text(
        'model = "gpt-5"\n'
        '[tui]\n'
        'theme = "beta"\n'
        'raw_output_mode = true\n'
    )

    async def run():
        app = ConfigHarness(lang)
        async with app.run_test(size=(120, 34)) as pilot:
            await pilot.click("#maint-tab-config")
            await pilot.pause()
            panel = app.query_one("#maintenance-config-panel", ConfigPanel)
            panel.query_one("#config-group-model", Checkbox).value = True
            await pilot.pause()

            # #config-show-unset is OFF by default; only non-unset fields appear, sorted conflict -> partial -> same
            show_unset = panel.query_one("#config-show-unset", Checkbox)
            assert show_unset.value is False
            table = panel.query_one("#config-field-table", DataTable)
            row_keys = [str(k.value) for k in table.rows]
            assert len(row_keys) == 5
            assert row_keys[0] == "tui.theme"
            assert set(row_keys[1:3]) == {"tui.vim_mode_default", "model_reasoning_effort"}
            assert set(row_keys[3:5]) == {"tui.raw_output_mode", "model"}
            assert [panel._snapshot.field_row(k).status for k in row_keys] == [
                "conflict", "partial", "partial", "same", "same",
            ]
            assert not panel.query_one("#config-unset-note").display

            # Column 1 displays human-readable field names (not raw TOML key); right header shows raw TOML key
            first_col = str(table.get_row("tui.theme")[0])
            assert first_col != "tui.theme"
            header_text = str(panel.query_one("#config-field-header", Static).content)
            assert "tui.theme" in header_text

            # Live Bug 2: placeholder is concise and does NOT repeat #config-edit-hint
            _select_field(panel, "tui.theme")
            await pilot.pause()
            inp = panel.query_one("#config-edit-input", Input)
            hint = str(panel.query_one("#config-edit-hint", Static).content)
            assert inp.placeholder in ("输入新值…", "Enter value…")
            assert inp.placeholder != hint

            # Create second conflict so #config-next-conflict is visible, and check geometry across sizes
            child.write_text(
                'model = "gpt-5"\n'
                'model_reasoning_effort = "low"\n'
                '[tui]\n'
                'theme = "beta"\n'
                'raw_output_mode = true\n'
            )
            panel.refresh_snapshot()
            await pilot.pause(0.2)
            _select_field(panel, "tui.theme")
            await pilot.pause()

            for width, height in ((120, 34), (100, 30), (80, 24), (50, 20)):
                await pilot.resize_terminal(width, height)
                await pilot.pause()
                next_btn = panel.query_one("#config-next-conflict", Button)
                sync_btn = panel.query_one("#config-sync-from-source", Button)
                right_pane = panel.query_one("#config-right-pane")
                assert next_btn.display and next_btn.region.width > 0
                assert next_btn.region.right <= right_pane.content_region.right
                assert sync_btn.region.right <= right_pane.content_region.right
                assert cell_len(str(next_btn.label)) <= next_btn.content_size.width

            # Toggling #config-show-unset reveals unset fields at the bottom
            show_unset.value = True
            await pilot.pause()
            assert len(table.rows) > 5
            assert str(list(table.rows)[-1].value) != "tui.theme"

    asyncio.run(run())


def test_config_all_unset_fallback_keeps_table_nonempty(config_homes):
    async def run():
        app = ConfigHarness("zh")
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.click("#maint-tab-config")
            await pilot.pause()
            panel = app.query_one("#maintenance-config-panel", ConfigPanel)
            assert panel.query_one("#config-show-unset", Checkbox).value is False
            table = panel.query_one("#config-field-table", DataTable)
            assert len(table.rows) > 0
            note = panel.query_one("#config-unset-note", Static)
            assert note.display and "暂无已设置项" in str(note.content)

    asyncio.run(run())


def test_persistent_effort_available_only_for_supported_targets(config_homes):
    _, primary, child = config_homes
    for path in (primary, child):
        path.write_text('model = "model-a"\nmodel_reasoning_effort = "high"\n')
    (primary.parent / "models_cache.json").write_text(
        '{"models":[{"slug":"model-a","supported_reasoning_levels":[{"effort":"persistent"}]}]}'
    )

    async def run():
        app = ConfigHarness("en")
        async with app.run_test(size=(110, 32)) as pilot:
            await pilot.click("#maint-tab-config")
            await pilot.pause()
            panel = app.query_one("#maintenance-config-panel", ConfigPanel)
            await pilot.click("#config-group-model")
            await pilot.pause()
            _select_field(panel, "model_reasoning_effort")
            await pilot.pause()
            hint = panel.query_one("#config-edit-hint", Static)
            assert "persistent unverified for target model" in str(hint.content)
            edit_select = panel.query_one("#config-edit-select", Select)
            select_values = [val for _, val in edit_select._options[1:]]
            assert "persistent" not in select_values
            panel.query_one("#config-edit-target", Select).value = ".codex"
            await pilot.pause()
            assert "persistent" in str(hint.content)
            assert "persistent unverified for target model" not in str(hint.content)
            panel.query_one("#config-edit-select", Select).value = "persistent"
            assert await pilot.click("#config-edit-preview")
            await wait_status(panel, pilot, "Review single-field diff")

    asyncio.run(run())


def test_config_auto_decoupled_and_narrow_height_polish(config_homes):
    async def run():
        app = ConfigHarness("en")
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.click("#maint-tab-config")
            await pilot.pause()
            panel = app.query_one("#maintenance-config-panel", ConfigPanel)
            cat_row = panel.query_one("#config-cat-row")
            auto_row = panel.query_one("#config-auto-row")
            assert len(list(cat_row.query(Checkbox))) == 5
            assert not cat_row.query("#config-auto")
            assert auto_row.query("#config-auto") and auto_row.query("#config-save")
            for cb in cat_row.query(Checkbox):
                assert cb.region.right <= 100

            await pilot.resize_terminal(80, 24)
            await pilot.pause()
            left = panel.query_one("#config-left-pane")
            right = panel.query_one("#config-right-pane")
            assert left.region.height <= 7
            assert right.region.y <= 14

    asyncio.run(run())


@pytest.mark.parametrize(
    ("lang", "exc_msg", "expected"),
    [
        ("zh", "Persistent 模型能力无法确认 / Persistent model capability unknown", "Persistent 模型能力无法确认"),
        ("en", "Persistent 模型能力无法确认 / Persistent model capability unknown", "Persistent model capability unknown"),
        ("zh", "目标模型的 Persistent 能力未获确认 / Persistent model support unverified", "目标模型的 Persistent 能力未获确认"),
        ("en", "目标模型的 Persistent 能力未获确认 / Persistent model support unverified", "Persistent model support is unverified"),
    ],
)
def test_config_surfaces_safe_persistent_capability_errors(config_homes, monkeypatch, lang, exc_msg, expected):
    _, primary, child = config_homes
    primary.write_text('model = "secret-model-xyz"\nmodel_reasoning_effort = "high"\n')
    child.write_text('model = "secret-model-xyz"\nmodel_reasoning_effort = "low"\n')

    def fail_preview(*_args, **_kwargs):
        raise ValueError(f"{exc_msg} secret-model-xyz")

    monkeypatch.setattr("codex_auto.config_sync.preview", fail_preview)

    async def run():
        app = ConfigHarness(lang)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.click("#maint-tab-config")
            await pilot.pause()
            panel = app.query_one("#maintenance-config-panel", ConfigPanel)
            await pilot.click("#config-preview")
            await wait_status(panel, pilot, expected)
            status_text = str(panel.query_one("#config-status", Static).content)
            assert "secret-model-xyz" not in status_text
            assert panel.query_one("#config-status", Static).has_class("status-error")

    asyncio.run(run())


def test_config_group_toggle_resets_editor_when_selected_field_changes(config_homes):
    _, primary, child = config_homes
    primary.write_text('model = "model-a"\nmodel_reasoning_effort = "persistent"\n')
    child.write_text('model = "model-a"\nmodel_reasoning_effort = "high"\n')

    async def run():
        app = ConfigHarness("zh")
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.click("#maint-tab-config")
            await pilot.pause()
            panel = app.query_one("#maintenance-config-panel", ConfigPanel)
            # Default ui/presets/keymap have no set keys, so fallback selects an unset field
            assert panel._selected_field != "model_reasoning_effort"
            await pilot.click("#config-group-model")
            await pilot.pause()
            assert panel._selected_field == "model_reasoning_effort"
            assert panel.query_one("#config-edit-select", Select).display
            assert not panel.query_one("#config-edit-input", Input).display
            hint = str(panel.query_one("#config-edit-hint", Static).content)
            assert "部分目标模型未确认支持 persistent" in hint

    asyncio.run(run())
