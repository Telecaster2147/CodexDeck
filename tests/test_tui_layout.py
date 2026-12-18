"""Responsive layouts, zoom and terminal reflow."""

from __future__ import annotations

import unittest
from dataclasses import replace

from textual.widgets import DataTable, Input, ListView, RichLog, Static

from codexdeck.models import (
    CurrentOperationSummary,
    TerminalCapability,
    TerminalChunk,
    TerminalSessionSummary,
)
from codexdeck.presentation.tui.textual_app import CodexDeckApp, NavigationItem, ShortcutFooter
from tests.test_tui import FakeEngine, make_snapshot


class LayoutTests(unittest.IsolatedAsyncioTestCase):
    """Responsive layouts, zoom and terminal reflow."""

    async def test_responsive_breakpoints_rows_and_terminal_floor(self) -> None:
        for size, compact in (
            ((120, 30), False),
            ((96, 24), False),
            ((80, 24), True),
            ((60, 20), True),
        ):
            with self.subTest(size=size):
                snapshot = make_snapshot(1)
                snapshot.sessions[0].current_operation = CurrentOperationSummary(
                    "shell",
                    "exec",
                    "pytest tests/test_core.py with a deliberately long suffix",
                    None,
                    tool_count=1,
                    file_count=2,
                )
                if size in {(80, 24), (60, 20)}:
                    terminal = TerminalSessionSummary(
                        "terminal-floor",
                        process_id="700",
                        status="running",
                        process_active=True,
                        capability=TerminalCapability.POLL_TRANSCRIPT,
                        chunks=(TerminalChunk("floor", 1.0, text="visible output\n"),),
                    )
                    snapshot.sessions[0].terminal_sessions = [terminal]
                    if size == (60, 20):
                        snapshot.sessions[0].terminal_sessions.append(
                            replace(terminal, terminal_id="terminal-floor-2")
                        )
                app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)
                async with app.run_test(size=size) as pilot:
                    await pilot.pause()
                    self.assertEqual(app.screen.has_class("compact"), compact)
                    self.assertEqual(app.query_one("#app-header", Static).size.height, 1)
                    self.assertFalse(app.query_one("#status-line", Static).display)
                    self.assertEqual(app.query_one(ShortcutFooter).size.height, 1)
                    row = next(item for item in app.query(NavigationItem) if item.kind == "session")
                    self.assertLessEqual(row.size.height, 2)

                    if size in {(80, 24), (60, 20)}:
                        await pilot.press("enter", "3")
                        await pilot.pause()
                        self.assertGreater(
                            app.query_one("#terminal-output", RichLog).size.height,
                            0,
                        )
                        self.assertEqual(
                            app.query_one("#terminal-list", DataTable).display,
                            size == (60, 20),
                        )

        small_snapshot = make_snapshot()
        small_app = CodexDeckApp(FakeEngine(small_snapshot), small_snapshot, sampling=False)
        async with small_app.run_test(size=(40, 10)) as pilot:
            await pilot.pause()
            self.assertTrue(small_app.screen.has_class("too-small"))
            self.assertIn(
                "终端尺寸过小",
                str(small_app.query_one("#too-small", Static).render()),
            )

    async def test_narrow_detail_keeps_input_focus_and_navigation_scroll_in_sync(self) -> None:
        snapshot = make_snapshot(16)
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)
        async with app.run_test(size=(72, 24)) as pilot:
            listing = app.query_one("#session-list", ListView)
            search = app.query_one("#search", Input)
            activity = app.query_one("#activity-panel", RichLog)
            output = app.query_one("#terminal-output", RichLog)
            footer = app.query_one(ShortcutFooter)

            for width, height in ((72, 24), (50, 20), (80, 24), (95, 24)):
                with self.subTest(width=width):
                    await pilot.resize_terminal(width, height)
                    listing.index = len(listing.children) - 2
                    await pilot.pause()
                    listing.scroll_end(animate=False, immediate=True, x_axis=False)
                    await pilot.pause()
                    selection = app.selected_key
                    scroll = listing.scroll_y
                    self.assertGreater(scroll, 0)
                    self.assertFalse(search.display)

                    await pilot.press("1")
                    self.assertIs(app.focused, activity)
                    self.assertEqual(footer.context, "activity")
                    keys = footer.query(".shortcut-key")
                    hints = " ".join(str(widget.render()) for widget in keys)
                    self.assertIn("Esc 返回", hints)
                    self.assertIn("! 待处理", hints)
                    self.assertIn("q 退出", hints)
                    self.assertTrue(all(widget.region.right <= footer.region.right for widget in keys))

                    await pilot.press("2")
                    self.assertIs(app.focused, output)
                    self.assertEqual(footer.context, "terminal-output")
                    self.assertEqual(search.value, "")
                    await pilot.press("escape")
                    self.assertIs(app.focused, listing)
                    self.assertEqual(app.selected_key, selection)
                    self.assertEqual(listing.scroll_y, scroll)

                    await pilot.press("/")
                    self.assertTrue(search.display)
                    self.assertIs(app.focused, search)
                    await pilot.press("escape", "enter")
                    self.assertIs(app.focused, output)
                    await pilot.click("#activity-tab")
                    self.assertEqual(footer.context, "activity")
                    await pilot.press("3")
                    self.assertIs(app.focused, output)
                    await pilot.press("/", "a", "enter")
                    self.assertIs(app.focused, output)
                    await pilot.press("escape")
