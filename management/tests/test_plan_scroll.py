import asyncio

import pytest
from textual.app import App
from textual.containers import VerticalScroll
from textual.widgets import Button, Input

from codexdeck_management.maintenance import PlanScreen


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_keyboard_scroll_and_confirm_without_losing_phrase(lang):
    plan = {
        "step": {"op": "delete"},
        "scope": [],
        "issues": [],
        "details": {"skipped_shared": {str(i): "protected" for i in range(30)}},
    }

    async def check():
        app = App()
        choices = []
        async with app.run_test(size=(50, 20)) as pilot:
            screen = PlanScreen([plan], "abc123", lang=lang)
            app.push_screen(screen, choices.append)
            await pilot.pause()
            body = screen.query_one(VerticalScroll)
            await pilot.press("r", "pagedown")
            assert body.scroll_y > 0
            assert app.focused.value == "r"
            await pilot.press("pageup", "backspace", *"abc123", "enter")
            assert body.scroll_y == 0
            assert not choices
            await pilot.press("tab", "tab", "tab")
            assert app.focused.id == "plan-apply"
            await pilot.press("enter")
            assert choices == ["apply"]

    asyncio.run(check())


@pytest.mark.parametrize("lang", ["zh", "en"])
@pytest.mark.parametrize("blocked", [True, False])
def test_long_plan_keeps_confirmation_visible_after_resize(lang, blocked):
    path = "/fixture/" + "long-folder/" * 12
    plan = {
        "step": {"op": "delete"},
        "scope": [path],
        "issues": [f"{i} {path}" for i in range(30)] if blocked else [],
        "details": {"skipped_shared": {str(i): path for i in range(30)}},
    }

    async def check():
        app = App()
        async with app.run_test(size=(112, 28)) as pilot:
            screen = PlanScreen([plan], "abcd1234", lang=lang)
            app.push_screen(screen)
            for width, height in ((112, 28), (60, 20), (50, 20), (112, 28)):
                await pilot.resize_terminal(width, height)
                await pilot.pause()
                body = screen.query_one(VerticalScroll)
                assert body.size.height > 1 and body.max_scroll_y > 0
                for selector in ("#plan-cancel", "#plan-apply", "#plan-phrase"):
                    widget = screen.query_one(selector)
                    assert screen.region.contains_region(widget.region)
                    assert widget.region.height > 0
                body.focus()
                await pilot.press("end")
                await pilot.pause()
                assert body.scroll_y > 0
                screen.query_one(Input).value = "abcd1234"
                await pilot.pause()
                assert screen.query_one("#plan-apply", Button).disabled is blocked
            await pilot.press("escape")
            assert app.screen is not screen

    asyncio.run(check())
