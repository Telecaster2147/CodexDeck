import asyncio

import pytest
from test_config_panel import ConfigHarness, _select_field, config_homes, wait_status  # noqa: F401
from textual.widgets import Select, Static

from codexdeck_management.config_panel import ConfigPanel

_KEY_BINDINGS = (
    "change_host",
    "choose_cloud_environment",
    "clear_terminal",
    "close_sidebar_tab",
    "copy",
    "equalize_pane_widths",
    "find_transcript",
    "focus_activity",
    "focus_main_composer",
    "focus_pane_left",
    "focus_pane_right",
    "focus_sidebar_tabs",
    "hide_all_sidebars",
)


def test_config_preview_scrolls_long_conflicts_and_hides_preset_text(config_homes):  # noqa: F811
    _, primary, child = config_homes
    prompt = "Synthetic private preset text"
    for path, key in ((primary, "ctrl-a"), (child, "ctrl-b")):
        lines = ["[tui.keymap.global]"] + [f'{name} = "{key}"' for name in _KEY_BINDINGS]
        if path == primary:
            lines += ["", "[tui.presets.1]", f'input = "{prompt}"', 'label = "Preset label"']
        path.write_text("\n".join(lines) + "\n")

    async def run():
        app = ConfigHarness("en")
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.click("#maint-tab-config")
            await pilot.pause()
            panel = app.query_one("#maintenance-config-panel", ConfigPanel)
            await pilot.click("#config-preview")
            await wait_status(panel, pilot, "Review the batch sync preview.")
            assert len(panel._conflict_options) == len(_KEY_BINDINGS)

            summary = str(panel.query_one("#config-sync-preview", Static).content)
            assert "tui.presets.1" in summary and "← .codex" in summary
            assert prompt not in summary
            assert prompt not in child.read_text()

            # Resize to 50x20, select the last keymap conflict, verify dropdown shows actual values
            await pilot.resize_terminal(50, 20)
            await pilot.pause()
            last_field = f"tui.keymap.global.{_KEY_BINDINGS[-1]}"
            _select_field(panel, last_field)
            await pilot.pause()
            conflict_select = panel.query_one("#config-conflict-select", Select)
            conflict_select.scroll_visible(animate=False)
            await pilot.pause()
            conflict_select.focus()
            await pilot.press("enter")
            overlay = conflict_select.query_one("SelectOverlay")
            assert ".codex · ctrl-a" in str(overlay.get_option_at_index(1).prompt)
            assert "work · ctrl-b" in str(overlay.get_option_at_index(2).prompt)
            await pilot.press("down", "enter")
            await pilot.pause()
            assert conflict_select.value == ".codex"

            await pilot.click("#config-preview")
            await wait_status(panel, pilot, "Review the batch sync preview.")
            await pilot.click("#config-apply")
            await wait_status(panel, pilot, "Reviewed batch changes synced.")
            assert prompt in child.read_text()
            assert child.read_text().count('= "ctrl-a"') == 1
            assert child.read_text().count('= "ctrl-b"') == len(_KEY_BINDINGS) - 1

    asyncio.run(run())


async def _tab_to(pilot, widget_id, key="tab"):
    for _ in range(30):
        focused = pilot.app.focused
        if focused and focused.id == widget_id:
            return
        await pilot.press(key)
    pytest.fail(f"Could not reach {widget_id} with {key}")


@pytest.mark.parametrize("size", [(50, 20), (120, 20)])
def test_keyboard_edit_review_and_clear(config_homes, size):  # noqa: F811
    _, primary, child = config_homes
    for path in (primary, child):
        path.write_text("[tui]\nvim_mode_default = true\n")

    async def run():
        app = ConfigHarness("en")
        async with app.run_test(size=size) as pilot:
            await pilot.press("c", "shift+tab", "space", "tab")
            panel = app.query_one(ConfigPanel)
            assert app.focused.id == "config-field-table"

            async def preview_theme(key):
                for _ in range(10):
                    if panel._selected_field == "tui.theme":
                        break
                    await pilot.press(key)
                assert panel._selected_field == "tui.theme"
                await _tab_to(pilot, "config-edit-input")
                await pilot.press(*"crodpjk", "enter")
                await wait_status(panel, pilot, "Review single-field diff")
                assert app.focused.id == "config-right-pane"
                assert "crodpjk" in str(panel.query_one("#config-edit-preview-box", Static).content)
                assert "theme" not in primary.read_text()

            await preview_theme("j")
            await _tab_to(pilot, "config-show-unset", "shift+tab")
            await pilot.press("space")
            assert panel._selected_field == "tui.vim_mode_default"
            assert panel.query_one("#config-edit-apply").disabled
            await pilot.press("space", "tab")
            await preview_theme("down")
            scroller = panel.query_one("#config-scroll-shell" if size[0] < 100 else "#config-right-pane")
            await pilot.press("pageup")
            await pilot.pause()
            before = scroller.scroll_y
            await pilot.press("pagedown")
            await pilot.pause()
            assert scroller.scroll_y > before
            await _tab_to(pilot, "config-edit-apply")
            await pilot.press("enter")
            await wait_status(panel, pilot, "Config updated")
            assert all('theme = "crodpjk"' in path.read_text() for path in (primary, child))
            await _tab_to(pilot, "config-edit-clear")
            await pilot.press("enter")
            await wait_status(panel, pilot, "Review single-field diff")
            assert "crodpjk" in primary.read_text()
            await _tab_to(pilot, "config-edit-apply")
            await pilot.press("enter")
            await wait_status(panel, pilot, "Config updated")
            assert all("theme" not in path.read_text() for path in (primary, child))

    asyncio.run(run())


def test_keyboard_cycle_conflicts_and_change_source(config_homes):  # noqa: F811
    _, primary, child = config_homes
    for path, flag in ((primary, "true"), (child, "false")):
        path.write_text(f'[tui]\ntheme = "{flag}"\nvim_mode_default = {flag}\nraw_output_mode = {flag}\n')

    async def run():
        app = ConfigHarness("en")
        async with app.run_test(size=(50, 20)) as pilot:
            await pilot.press("c")
            panel = app.query_one(ConfigPanel)
            await _tab_to(pilot, "config-next-conflict")
            seen = {panel._selected_field}
            for _ in range(2):
                await pilot.press("enter")
                await pilot.pause(0.35)
                seen.add(panel._selected_field)
            assert len(seen) == 3
            await _tab_to(pilot, "config-conflict-select", "shift+tab")
            await pilot.press("enter", "down", "enter", "tab", "enter")
            await wait_status(panel, pilot, "Review single-field diff")
            await _tab_to(pilot, "config-conflict-select")
            await pilot.press("enter", "down", "enter")
            assert panel.query_one("#config-edit-apply").disabled

    asyncio.run(run())
