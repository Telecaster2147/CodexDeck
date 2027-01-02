"""Cold-start palette navigation and bilingual key coverage."""

import asyncio
import re

import pytest
from codexdeck.preferences import CodexDeckPreferences
from test_dashboard import Engine, MonitorSnapshot, _setup_sandbox, dashboard

from codexdeck_management.i18n import HELP_SECTIONS, MAINT, SHELL


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_management_bindings_have_actions_and_visible_help(lang):
    labels = {"comma": ",", "full_stop": ".", "plus": "+", "slash": "/", "escape": "Esc",
              "left": "←", "right": "→", "space": "Space", "ctrl+space": "Ctrl+Space",
              "ctrl+@": "Ctrl+Space"}
    for number, page in dashboard.PAGES.items():
        rows = HELP_SECTIONS[lang][number - 1][1]
        keys = " ".join(key.replace(" / ", " ") for key, _ in rows)
        for binding in page.BINDINGS:
            name = binding.action.partition("(")[0]
            assert callable(getattr(page, "action_" + name))
            label = labels.get(binding.key, binding.key)
            if label == "Ctrl+Space":
                assert any(label in description for _, description in rows)
            else:
                assert re.search(r"(?<![a-zA-Z])" + re.escape(label) + r"(?![a-zA-Z])", keys), label


def test_palette_keyboard_navigation_before_first_visit(tmp_path, monkeypatch):
    _setup_sandbox(tmp_path, monkeypatch)

    async def exercise():
        app = dashboard.Dashboard(
            Engine(), MonitorSnapshot("", 2.0, []), sampling=False,
            preferences=CodexDeckPreferences(language="en", startup_animation=False),
        )
        async with app.run_test(size=(80, 24)) as pilot:
            commands = {title: cb for title, _, cb in app.deck_palette_commands()}
            assert not app.pages
            await pilot.press("ctrl+p", *"filter workspace")
            await pilot.pause(0.4)
            await pilot.press("enter")
            await pilot.pause(0.4)
            assert app.page == 3 and app.focused.id == "library-workspace"
            await commands[SHELL["en"]["browse_groups"][0]]()
            await pilot.pause(0.4)
            assert app.page == 2 and app.focused.id == "quota-browse-list"
            await pilot.press("escape")
            await commands[SHELL["en"]["open_storage"][0]]()
            await pilot.pause(0.4)
            assert app.page == 4 and app.focused.id == "storage-scan"
            await commands[MAINT["en"]["palette_rescan"][0]]()
            await pilot.pause(0.3)
            assert app.pages[4].active_tab == "tools"

    asyncio.run(exercise())
