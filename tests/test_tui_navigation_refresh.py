from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from textual.widgets import ListView

from codexdeck.preferences import CodexDeckPreferences
from codexdeck.presentation.tui.navigation import NavigationItem
from codexdeck.presentation.tui.textual_app import CodexDeckApp
from tests.test_tui import FakeEngine, make_snapshot


class NavigationRefreshTests(IsolatedAsyncioTestCase):
    async def test_stable_navigation_reuses_widgets(self):
        snapshot = make_snapshot(5)
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False,
                           preferences=CodexDeckPreferences(startup_animation=False))
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            view = app.query_one("#session-list", ListView)
            rows = tuple(view.children)
            self.assertTrue(rows)
            with patch.object(NavigationItem, "__init__", side_effect=AssertionError("unexpected widget allocation")):
                await app._rebuild_navigation()
            self.assertEqual(tuple(view.children), rows)
