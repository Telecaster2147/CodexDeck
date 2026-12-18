"""Polling, live session navigation and inspector updates."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from textual.css.query import NoMatches
from textual.widgets import RichLog, Static

from codexdeck.models import AxisCompleteness, NormalizedEvent, SessionCompleteness
from codexdeck.presentation.tui.textual_app import CodexDeckApp, NavigationItem, SessionInspector
from tests.test_tui import FakeEngine, make_snapshot


class RefreshTests(unittest.IsolatedAsyncioTestCase):
    """Polling, live session navigation and inspector updates."""

    def test_live_poll_uses_fast_event_refresh_between_full_samples(self) -> None:
        snapshot = make_snapshot(1)
        engine = FakeEngine(snapshot)
        app = CodexDeckApp(engine, snapshot, sampling=False)
        samples: list[bool] = []
        app._start_sample = lambda *, full: samples.append(full)  # type: ignore[method-assign]

        app.sampling = True
        app._poll_live_events()

        self.assertEqual(samples, [False])
        self.assertEqual(engine.full_samples, 0)
        self.assertEqual(engine.event_samples, 0)

    async def test_clock_tick_updates_ages_without_rebuilding_widgets_or_logs(self) -> None:
        snapshot = make_snapshot(1)
        snapshot.sessions[0].events = [NormalizedEvent(10, "MODEL_PROGRESS", "progress")]
        engine = FakeEngine(snapshot)
        app = CodexDeckApp(engine, snapshot, sampling=False)

        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            navigation = list(app.query(NavigationItem))
            log = app.query_one("#activity-panel", RichLog)
            line_count = len(log.lines)
            await app._clock_tick()
            await pilot.pause()
            self.assertEqual(
                [id(item) for item in app.query(NavigationItem)], [id(item) for item in navigation]
            )
            self.assertEqual(len(log.lines), line_count)
            self.assertEqual(engine.full_samples, 0)
            self.assertEqual(engine.event_samples, 0)
            inspector = app.query_one(SessionInspector)
            with (
                patch.object(inspector, "show_session", wraps=inspector.show_session) as show,
                patch.object(log, "clear", wraps=log.clear) as clear,
                patch.object(log, "write", wraps=log.write) as write,
            ):
                await app._clock_tick()
                await pilot.pause()

            show.assert_not_called()
            clear.assert_not_called()
            write.assert_not_called()

    async def test_navigation_rebuild_handles_unmounted_and_concurrent_requests(self) -> None:
        snapshot = make_snapshot(1)
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(120, 30)):
            with patch.object(app, "query_one", side_effect=NoMatches("screen is unmounted")):
                await app._rebuild_navigation()

            self.assertFalse(app.rebuilding)
            app.rebuilding = True
            await app._rebuild_navigation()
            self.assertTrue(app.navigation_dirty)

    async def test_unchanged_fast_samples_do_not_update_widgets(self) -> None:
        snapshot = make_snapshot(1)
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(72, 24)) as pilot:
            await pilot.pause()
            inspector = app.query_one(SessionInspector)
            status = app.query_one("#status-line", Static)
            with (
                patch.object(inspector, "show_session", wraps=inspector.show_session) as show,
                patch.object(status, "update", wraps=status.update) as update,
            ):
                for _ in range(100):
                    app._finish_sample(snapshot, "")
                await pilot.pause()

            show.assert_not_called()
            update.assert_not_called()

    async def test_wide_layout_header_and_inspector_refresh(self) -> None:
        snapshot = make_snapshot()
        snapshot.generated_at = "2000-01-01T03:04:05+00:00"
        engine = FakeEngine(snapshot)
        app = CodexDeckApp(engine, snapshot, sampling=False)

        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            self.assertEqual(len(app.query(NavigationItem)), 4)
            title = str(app.query_one("#session-title", Static).render())
            self.assertIn("Session 0", title)
            self.assertEqual(engine.pinned, snapshot.sessions[0])
            self.assertFalse(app.screen.has_class("compact"))
            header = str(app.query_one("#app-header", Static).render())
            self.assertIn("会话 3", header)
            self.assertIn("已隐藏 0", header)
            self.assertIn("异常 0", header)
            self.assertNotIn("03:04:05", header)
            self.assertNotIn("SAMPLE", header)

            refreshed = make_snapshot(1)
            refreshed.sessions[0].process.session_title = "Refreshed session"
            app._apply_snapshot(refreshed)
            await pilot.pause()
            self.assertEqual(len(app.query(NavigationItem)), 2)
            self.assertIn(
                "Refreshed session",
                str(app.query_one("#session-title", Static).render()),
            )

    async def test_inspector_header_exposes_incomplete_state_axes(self) -> None:
        snapshot = make_snapshot(1)
        snapshot.sessions[0].completeness = SessionCompleteness(
            lifecycle=AxisCompleteness("lifecycle", complete=False),
            attention=AxisCompleteness("attention", complete=False),
        )
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            health = str(app.query_one("#health-strip", Static).render())
            self.assertNotIn("证据不完整", health)
            self.assertNotIn("lifecycle", health)
