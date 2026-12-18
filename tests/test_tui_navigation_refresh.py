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

    async def test_pending_counts_follow_snapshot_and_visibility(self):
        from codexdeck.models import AttentionRequest, AttentionState

        snapshot = make_snapshot(2)
        session = snapshot.sessions[1]
        session.attention_request = AttentionRequest(AttentionState.APPROVAL)
        session.attention = AttentionState.APPROVAL
        session.process.process_group_id = 20
        session.process.foreground_process_group_id = 10
        session.process.terminal = "pts/3"
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)
        self.assertEqual(app._session_counts()[:3], (1, 1, 0))
        self.assertEqual(app._session_counts(include_hidden=True)[:3], (2, 0, 1))
        app.snapshot = make_snapshot(2)
        self.assertEqual(app._session_counts(include_hidden=True)[:3], (2, 0, 0))
