import asyncio

from test_config_panel import ConfigHarness, config_homes, wait_status  # noqa: F401
from textual.widgets import Select, Static

_KEY_BINDINGS = (
    "change_host", "choose_cloud_environment", "clear_terminal", "close_sidebar_tab", "copy",
    "equalize_pane_widths", "find_transcript", "focus_activity", "focus_main_composer",
    "focus_pane_left", "focus_pane_right", "focus_sidebar_tabs", "hide_all_sidebars",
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
            await pilot.click("#maintenance-config")
            screen = app.screen
            await pilot.click("#config-preview")
            await wait_status(screen, pilot, "Review the sync preview.")
            assert len(screen.query("#config-conflicts Select")) == len(_KEY_BINDINGS)
            summary = str(screen.query_one("#config-summary", Static).content)
            assert "Update · tui.presets.1 ← .codex" in summary
            assert prompt not in summary and "Preset label" not in summary
            assert prompt not in child.read_text()
            body = screen.query_one("#config-body")
            last = screen.query_one(f"#config-source-{len(_KEY_BINDINGS) - 1}", Select)
            await pilot.resize_terminal(50, 20)
            last.focus()
            await pilot.wait_for_scheduled_animations()
            assert body.scroll_y > 0 and last.region in body.region
            await pilot.press("enter", "down", "enter")
            assert last.value == ".codex"
            await pilot.click("#config-preview")
            await wait_status(screen, pilot, "Review the sync preview.")
            await pilot.click("#config-apply")
            await wait_status(screen, pilot, "Reviewed changes synced.")
            assert prompt in child.read_text()
            assert child.read_text().count('= "ctrl-a"') == 1
            assert child.read_text().count('= "ctrl-b"') == len(_KEY_BINDINGS) - 1

    asyncio.run(run())
