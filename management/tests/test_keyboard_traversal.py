"""Check the actual Tab order with the full app, including modal screens."""

import asyncio

import pytest
from codexdeck.preferences import CodexDeckPreferences
from test_dashboard import Engine, MonitorSnapshot, _setup_sandbox, dashboard
from textual.widgets import Button, Checkbox, Input, Select, SelectionList, Switch

from codex_auto.rotation import RotationState

_CONTROLS = (Button, Checkbox, Input, Select, SelectionList, Switch)


def _enabled_controls(screen):
    return {
        widget for widget in screen.query("*")
        if isinstance(widget, _CONTROLS)
        and widget.region.area and widget.visible and not widget.is_disabled
        and all(node.display for node in widget.ancestors_with_self)
    }


async def _walk(pilot):
    screen = pilot.app.screen
    await pilot.pause(0.25)
    expected = _enabled_controls(screen)
    assert expected
    visited = set()
    for _ in range(len(screen.focus_chain) + 2):
        await pilot.press("tab")
        focused = pilot.app.focused
        if focused in visited:
            break
        assert focused is not None and focused.is_on_screen and focused.region.area
        visited.add(focused)
    # Some actions become disabled when focus changes the current tool.
    missing = (expected & _enabled_controls(screen)) - visited
    assert not missing, [widget.id for widget in missing]


@pytest.mark.parametrize("width,lang", [(50, "zh"), (120, "en")])
def test_tab_order_across_pages_and_home_dialogs(tmp_path, monkeypatch, width, lang):
    _setup_sandbox(tmp_path, monkeypatch)
    for name in ("east", "west", "other"):
        (tmp_path / ".multicodex" / name).mkdir(parents=True)
    rotation = RotationState(tmp_path / "state")
    rotation.set_group("work", ["west", "east"])
    rotation.select("work")

    async def exercise():
        app = dashboard.Dashboard(
            Engine(), MonitorSnapshot("", 2.0, []), sampling=False,
            preferences=CodexDeckPreferences(language=lang, startup_animation=False),
        )
        async with app.run_test(size=(width, 20)) as pilot:
            await pilot.press("s")
            await _walk(pilot)
            await pilot.press("escape", "right_square_bracket")
            assert app.page == 2
            await _walk(pilot)
            for key in ("g", "e", "n", "i"):
                await pilot.press(key)
                assert app.screen is not app.default_screen
                await _walk(pilot)
                await pilot.press("escape")
            await pilot.press("alt+3")
            await _walk(pilot)
            await pilot.press("ctrl+g")
            assert app.page == 4
            for _ in range(10):
                if app.focused and app.focused.id == "maintenance-home":
                    break
                await pilot.press("tab")
            assert app.focused.id == "maintenance-home"
            await pilot.press("enter", "down", "down", "enter")
            assert app.focused.value
            await _walk(pilot)
            for key, tab in (("c", "config"), ("d", "storage")):
                await pilot.press(key)
                assert app.pages[4].active_tab == tab
                await _walk(pilot)

    asyncio.run(exercise())
