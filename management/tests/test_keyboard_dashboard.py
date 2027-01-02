"""Full dashboard checks for bindings that a single-page harness can't verify."""

import asyncio

import pytest
from codexdeck.preferences import CodexDeckPreferences
from test_dashboard import Engine, MonitorSnapshot, _setup_sandbox, dashboard

from codexdeck_management.panel_common import Choice, ChoiceDialog, ToggleDialog, ToggleOption


@pytest.mark.parametrize("width,language", [(50, "zh"), (120, "en")])
def test_dialog_keyboard_is_local_and_returns_to_the_table(tmp_path, monkeypatch, width, language):
    _setup_sandbox(tmp_path, monkeypatch)

    async def exercise():
        app = dashboard.Dashboard(
            Engine(), MonitorSnapshot("", 2.0, []), sampling=False,
            preferences=CodexDeckPreferences(language=language, startup_animation=False),
        )
        async with app.run_test(size=(width, 20)) as pilot:
            await pilot.press("f2")
            await pilot.pause()
            assert app.focused.id == "quota-table"
            answers = []
            confirm = ChoiceDialog(
                "Choice", "Long text\n" * 80,
                (Choice("keep", "Keep"), Choice("drop", "Drop")), confirm_name="abc",
            )
            await app.push_screen(confirm, answers.append)
            await pilot.press("f3", "ctrl+g", "a", "b", "enter")
            assert app.page == 2 and app.screen is confirm and not answers
            await pilot.press("c", "tab", "tab")
            assert app.focused.id == "drop"
            await pilot.press("shift+tab", "enter")
            assert answers == ["keep"] and app.focused.id == "quota-table"

            saves = []
            dialog = ToggleDialog("Prefs", "", (ToggleOption("one", "1"), ToggleOption("two", "2")),
                                  lambda key, value, done: saves.append((key, value, done)))
            await app.push_screen(dialog)
            await pilot.press("space", "space")
            assert app.focused.id == "one" and len(saves) == 1
            await pilot.press("tab")
            saves[0][2](True, "OK")
            await pilot.pause()
            assert app.focused.id == "two"
            await pilot.press("shift+tab", "space")
            assert saves[1][:2] == ("one", False)
            saves[1][2](None, "Busy")
            assert app.focused.value
            await pilot.press("escape", "f3")
            await pilot.pause()
            assert app.focused.id == "library-table"
            await pilot.press("slash", "q", "question_mark", "left_square_bracket")
            assert app.focused.value == "q?["
            assert app.query_one(".shortcut-quit").key == "Ctrl+Q"
            await pilot.press("ctrl+q")
            assert not app.is_running

    asyncio.run(exercise())


@pytest.mark.parametrize("key,page", [("ctrl+g", 2), ("left_square_bracket", 4)])
def test_first_page_key_during_startup(tmp_path, monkeypatch, key, page):
    _setup_sandbox(tmp_path, monkeypatch)

    async def exercise():
        app = dashboard.Dashboard(
            Engine(), MonitorSnapshot("", 2.0, []), sampling=False,
            preferences=CodexDeckPreferences(startup_animation=True),
        )
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.press(key)
            await pilot.pause()
            assert app.page == page

    asyncio.run(exercise())


def test_terminal_alt_number_encodings_and_text_entry(tmp_path, monkeypatch):
    from textual._xterm_parser import XTermParser

    _setup_sandbox(tmp_path, monkeypatch)

    async def exercise():
        app = dashboard.Dashboard(
            Engine(), MonitorSnapshot("", 2.0, []), sampling=False,
            preferences=CodexDeckPreferences(startup_animation=False),
        )
        async with app.run_test(size=(80, 24)) as pilot:
            for legacy in (True, False):
                for number in (2, 3, 4, 1):
                    sequence = f"\x1b{number}" if legacy else f"\x1b[{48 + number};3u"
                    event, = XTermParser().feed(sequence)
                    app.post_message(event)
                    await pilot.pause(0.35)
                    assert app.page == number
            await pilot.press("f3", "slash")
            for digit in "1234":
                event, = XTermParser().feed("\x1b" + digit)
                app.post_message(event)
                await pilot.pause()
            assert app.page == 3 and app.focused.value == "¡™£¢"

    asyncio.run(exercise())
