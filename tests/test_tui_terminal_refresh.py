from dataclasses import replace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from textual.widgets import RichLog

from codexdeck.models import TerminalChunk, TerminalSessionSummary
from codexdeck.preferences import CodexDeckPreferences
from codexdeck.presentation.tui.terminal_panel import TerminalPanel
from codexdeck.presentation.tui.textual_app import CodexDeckApp
from tests.test_tui import FakeEngine, make_snapshot


class TerminalRefreshTests(IsolatedAsyncioTestCase):
    async def test_hidden_stable_append_and_trim_conversions(self):
        snapshot = make_snapshot(1)
        session = snapshot.sessions[0]
        chunks = tuple(TerminalChunk(str(i), float(i), "stdout", f"line {i}\n", i) for i in range(4000))
        terminal = TerminalSessionSummary(
            "process", process_id="17", command="watch", status="running",
            process_active=True, chunks=chunks,
        )
        session.terminal_sessions = [terminal]
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False,
                           preferences=CodexDeckPreferences(startup_animation=False))
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            panel = app.query_one(TerminalPanel)
            with patch.object(panel, "_chunk_renderables", wraps=panel._chunk_renderables) as convert:
                panel.show_session(session, follow=True)
                panel.show_session(session, follow=True)
                self.assertEqual(convert.call_count, 0)
                # A hidden replacement must be displayed instead of the old 4,000 chunks.
                terminal = replace(terminal, chunks=chunks[-10:])
                session.terminal_sessions = [terminal]
                panel.show_session(session, follow=True)
                self.assertEqual(convert.call_count, 0)
                await pilot.press("2")
                await pilot.pause()
                self.assertEqual(convert.call_count, 10)
                panel.show_session(session, follow=True)
                self.assertEqual(convert.call_count, 10)
                terminal = replace(terminal, chunks=terminal.chunks + (TerminalChunk("new", 4000, "stdout", "new line", 4000),))
                session.terminal_sessions = [terminal]
                panel.show_session(session, follow=True)
                self.assertEqual(convert.call_count, 11)
                terminal = replace(terminal, chunks=terminal.chunks[2:])
                session.terminal_sessions = [terminal]
                panel.show_session(session, follow=True)
                self.assertEqual(convert.call_count, 20)
                log = app.query_one("#terminal-output", RichLog)
                output = "\n".join(line.text for line in log.lines)
                self.assertNotIn("line 3990", output)
                self.assertIn("new line", output)
