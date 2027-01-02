"""Responsive layouts, zoom and terminal reflow."""

from __future__ import annotations

import unittest
from dataclasses import replace

from rich.cells import cell_len
from textual.app import ComposeResult
from textual.command import CommandPalette
from textual.filter import NoColor
from textual.widgets import ContentSwitcher, DataTable, Input, ListView, RichLog, Static

from codexdeck.codex.thread_relations import ThreadRelation
from codexdeck.models import (
    AttentionRequest,
    AttentionState,
    CurrentOperationSummary,
    NormalizedEvent,
    SessionHealth,
    TerminalCapability,
    TerminalChunk,
    TerminalSessionSummary,
)
from codexdeck.presentation.tui.navigation import thread_branch_key
from codexdeck.presentation.tui.textual_app import CodexDeckApp, NavigationItem, ShortcutFooter
from codexdeck.presentation.tui.theme import LIGHT_STATE_COLORS, STATE_COLORS
from tests.test_tui import PROJECT_ROOT, FakeEngine, make_snapshot


class LayoutTests(unittest.IsolatedAsyncioTestCase):
    """Responsive layouts, zoom and terminal reflow."""

    async def _wait_for_transcript(self, pilot, log: RichLog) -> None:
        # The tab switches before Textual lays out and paints the deferred transcript.
        for _ in range(40):
            if log.lines:
                return
            await pilot.pause(0.02)
        self.assertTrue(log.lines, "terminal tab did not paint its transcript")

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

    async def test_integrated_header_budget_and_two_line_long_rows(self) -> None:
        class ManagedFixture(CodexDeckApp):
            CSS_PATH = PROJECT_ROOT / "src/codexdeck/presentation/tui/codexdeck.tcss"

            def compose(self) -> ComposeResult:
                for title in ("Page tabs", "Quota summary"):
                    row = Static(title)
                    row.styles.height = 1
                    yield row
                yield from super().compose()

            def on_mount(self) -> None:
                self.default_screen.add_class("managed")

            def navigation_row_context(self, session: SessionHealth) -> str:
                return "配置目录·a-very-long-home"

        snapshot = make_snapshot(7)
        title = "编码任务：[red]中文标题与Café混排[/red]" * 4
        for index, session in enumerate(snapshot.sessions):
            session.process.session_title = title
            if index:
                session.process.thread_relation = ThreadRelation(
                    parent_id=snapshot.sessions[index - 1].session_id, kind="subagent",
                )
        snapshot.sessions[-1].attention_request = AttentionRequest(AttentionState.APPROVAL)
        app = ManagedFixture(FakeEngine(snapshot), snapshot, sampling=False)
        app.expanded_threads.update(
            thread_branch_key(snapshot.instances[0], session.session_id)
            for session in snapshot.sessions[:-1]
        )
        async with app.run_test(size=(120, 30)) as pilot:
            for width, height, minimum in ((120, 30, 18), (96, 24, 12), (80, 24, 12), (50, 20, 8)):
                with self.subTest(width=width):
                    await pilot.resize_terminal(width, height)
                    await pilot.pause()
                    rows = tuple(row for row in app.query(NavigationItem) if row.kind == "session")
                    self.assertEqual(len(rows), 7)
                    self.assertTrue(all(row.size.height == 2 for row in rows))
                    for row in rows:
                        label = row.query_one(Static)
                        lines = str(label.render()).splitlines()
                        self.assertEqual(len(lines), 2)
                        self.assertLessEqual(max(map(cell_len, lines)), label.size.width)
                    branch_row = str(rows[-2].query_one(Static).render())
                    self.assertIn("▼ 1" if width in (96, 120) else "子代理", branch_row)
                    self.assertIn("编码任务", branch_row)
                    self.assertIn("a-very-long-home", str(rows[0].tooltip))
                    self.assertFalse(app.query_one("#app-header").display)
                    if width == 50:
                        await pilot.press("i")
                        values = [str(w.render()) for w in app.screen.query(".control-detail")]
                        self.assertIn(title, values[0])
                        self.assertIn("a-very-long-home", values[0])
                        self.assertIn(str(app.default_screen.query_one("#health-strip").tooltip), values)
                        await pilot.press("escape")

                    await pilot.press("1")
                    self.assertIn(title, str(app.query_one("#session-title", Static).tooltip))
                    log = app.query_one("#activity-panel", RichLog)
                    self.assertGreaterEqual(log.size.height, minimum)
                    await pilot.press("escape")

    async def test_rapid_resize_and_exit_at_the_terminal_floor(self) -> None:
        snapshot = make_snapshot(16)
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.press("1")
            detail = app.query_one("#activity-panel", RichLog)
            self.assertIs(app.focused, detail)

            for width, height in ((49, 20), (96, 24), (80, 19), (50, 20), (49, 20)):
                await pilot.resize_terminal(width, height)
            await pilot.press("q")

        self.assertIs(app.return_value, snapshot)

    async def test_light_theme_updates_existing_rows_and_logs(self) -> None:
        snapshot = make_snapshot(1)
        snapshot.sessions[0].events.append(NormalizedEvent(8.0, "WARNING", "warning example"))
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False, use_color=False)
        async with app.run_test(size=(120, 30)) as pilot:
            self.assertTrue(any(isinstance(item, NoColor) for item in app.get_line_filters()))
            self.assertTrue(app.screen.has_class("monochrome"))
            row = next(item for item in app.query(NavigationItem) if item.kind == "session")
            self.assertTrue(any(
                STATE_COLORS["muted"] in span.style for span in row._content.spans
            ))
            app._save_settings(replace(app.preferences, theme="textual-light"))
            await pilot.pause()
            self.assertIs(row, next(item for item in app.query(NavigationItem) if item.kind == "session"))
            self.assertTrue(any(
                LIGHT_STATE_COLORS["muted"] in span.style for span in row._content.spans
            ))
            log = app.query_one("#activity-panel", RichLog)
            self.assertIn(LIGHT_STATE_COLORS["warning"], str(log.lines))

    async def test_default_groups_sessions_by_workspace_with_home_context(self) -> None:
        snapshot = make_snapshot(2)
        snapshot.sessions[0].process.cwd = "/workspace/project-a"
        snapshot.sessions[1].process.cwd = "/workspace/project-b"
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            groups = [item for item in app.query(NavigationItem) if item.kind == "workspace"]
            self.assertEqual(len(groups), 2)
            labels = "\n".join(str(item.query_one(Static).render()) for item in groups)
            self.assertIn("/workspace/project-a", labels)
            self.assertIn("/workspace/project-b", labels)
            self.assertIn("个会话", labels)

    async def test_tabs_controls_and_search_are_application_managed(self) -> None:
        snapshot = make_snapshot()
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            await pilot.press("2")
            self.assertEqual(
                app.query_one("#detail-content", ContentSwitcher).current,
                "terminal-panel",
            )
            await pilot.press("?")
            await pilot.pause()
            self.assertEqual(len(app.screen_stack), 2)
            controls = "\n".join(str(item.render()) for item in app.screen.query(".control-detail"))
            self.assertIn("命令输出 搜索时跳到下一个匹配", controls)
            self.assertEqual(len(app.screen.query("#controls-runtime-strip")), 0)
            self.assertEqual(len(app.screen.query("#controls-runtime")), 0)
            await pilot.press("escape")
            search = app.query_one("#search", Input)
            search.value = "Session 2"
            await pilot.pause()
            self.assertEqual(len(app.query(NavigationItem)), 2)

        narrow_snapshot = make_snapshot(1)
        narrow = CodexDeckApp(FakeEngine(narrow_snapshot), narrow_snapshot, sampling=False)
        async with narrow.run_test(size=(60, 20)) as pilot:
            await pilot.pause()
            await pilot.press("?")
            await pilot.pause()
            dialog = narrow.screen.query_one("#controls-dialog")
            scroll = narrow.screen.query_one("#controls-scroll")
            self.assertLessEqual(dialog.size.width, 56)
            self.assertGreater(scroll.size.height, 0)
            self.assertGreater(scroll.virtual_size.height, scroll.size.height)
            await pilot.press("escape")
            self.assertEqual(len(narrow.screen_stack), 1)

    async def test_keyboard_enters_detail_and_keeps_tab_navigation_local(self) -> None:
        snapshot = make_snapshot(3)
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)
        async with app.run_test(size=(120, 30)) as pilot:
            listing = app.query_one("#session-list", ListView)
            selected = listing.index
            await pilot.press("z", "enter")
            self.assertEqual(app.zoom_mode, "")
            self.assertTrue(app.query_one("#activity-panel").has_focus)
            await pilot.press("escape")
            self.assertIs(app.focused, listing)
            for key in ("j", "k", "up", "down"):
                await pilot.press("tab", key)
                self.assertTrue(app.query_one("#activity-panel").has_focus)
                self.assertEqual(listing.index, selected)
                await pilot.press("escape")
            await pilot.press("tab", "right", "enter")
            self.assertTrue(app.query_one("#terminal-output").has_focus)
            await pilot.press("escape")
            self.assertIs(app.focused, listing)

    async def test_zooming_navigation_keeps_the_session_list_visible(self) -> None:
        snapshot = make_snapshot(2)
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            self.assertTrue(app.ENABLE_COMMAND_PALETTE)
            await pilot.press("ctrl+p")
            await pilot.pause()
            self.assertIsInstance(app.screen, CommandPalette)
            await pilot.press("escape")
            await pilot.pause()
            self.assertEqual(len(app.screen_stack), 1)

            await pilot.press("t")
            await pilot.pause()
            self.assertEqual(app.theme, "codexdeck-blue")

            session_list = app.query_one("#session-list", ListView)
            session_list.focus()
            await pilot.press("z")
            await pilot.pause()

            self.assertEqual(app.zoom_mode, "navigation")
            self.assertTrue(app.screen.has_class("zoom-navigation"))
            self.assertGreater(app.query_one("#navigation").size.width, 80)
            self.assertGreater(session_list.size.height, 0)
            self.assertFalse(app.query_one("#inspector").display)

            await pilot.press("z")
            await pilot.pause()
            self.assertEqual(app.zoom_mode, "")
            self.assertTrue(app.query_one("#inspector").display)

            await pilot.press("2")
            app.query_one("#terminal-panel").focus()
            await pilot.press("z")
            await pilot.pause()
            self.assertEqual(app.zoom_mode, "inspector")
            self.assertTrue(app.screen.has_class("zoom-inspector"))
            self.assertGreater(app.query_one("#inspector").size.width, 0)
            self.assertIn("已放大", str(app.query_one("#shortcut-status", Static).render()))
            await pilot.press("escape")
            await pilot.pause()
            self.assertEqual(app.zoom_mode, "")
            self.assertFalse(app.screen.has_class("zoom-inspector"))
            self.assertIn("已恢复", str(app.query_one("#shortcut-status", Static).render()))

            session_list.focus()
            await pilot.press("z")
            await pilot.resize_terminal(80, 24)
            await pilot.pause()
            self.assertTrue(app.compact)
            self.assertEqual(app.zoom_mode, "")
            self.assertFalse(app.screen.has_class("zoom-navigation"))

    async def test_footer_changes_with_focus_and_active_page(self) -> None:
        snapshot = make_snapshot(1)
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            footer = app.query_one(ShortcutFooter)
            rendered = " ".join(str(item.render()) for item in footer.query(".shortcut-key"))
            self.assertIn("Enter 打开", rendered)
            self.assertIn("会话", str(footer.query_one(".shortcut-mode").render()))
            quit_key = footer.query_one(".shortcut-quit")
            self.assertEqual(str(quit_key.render()), "q 退出")
            self.assertEqual(quit_key.region.right, footer.region.right)

            await pilot.press("3")
            await pilot.pause()
            rendered = " ".join(str(item.render()) for item in footer.query(".shortcut-key"))
            self.assertIn("n/N 匹配", rendered)
            self.assertNotIn("palette", rendered.lower())
            self.assertEqual(len(footer.query(".shortcut-quit")), 1)

            help_key = next(
                item
                for item in footer.query(".shortcut-key")
                if getattr(item, "trigger", "") == "question_mark"
            )
            await pilot.click(help_key)
            await pilot.pause()
            self.assertEqual(len(app.screen_stack), 2)
            await pilot.press("escape")

    async def test_terminal_tab_shows_read_only_transcript_and_preserves_scroll(self) -> None:
        snapshot = make_snapshot(1)
        chunks = tuple(
            TerminalChunk(
                f"source-{index}",
                float(index + 1),
                stream="stderr" if index == 20 else "stdout",
                text=f"line {index}\n",
                sequence=index,
            )
            for index in range(40)
        )
        snapshot.sessions[0].terminal_sessions = [
            TerminalSessionSummary(
                "terminal-1",
                process_id="777",
                command="server --watch",
                cwd="/work/repository",
                status="running",
                process_active=True,
                capability=TerminalCapability.POLL_TRANSCRIPT,
                association_status="ambiguous",
                correlation_source="call_id",
                retained_bytes=320,
                chunks=chunks,
            )
        ]
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.press("3")
            await pilot.pause()

            self.assertEqual(
                app.query_one("#detail-content", ContentSwitcher).current,
                "terminal-panel",
            )
            self.assertEqual(app.query_one("#terminal-list", DataTable).row_count, 1)
            header = str(app.query_one("#terminal-header", Static).render())
            self.assertNotIn("READ ONLY", header)
            self.assertNotIn("POLL", header)
            self.assertNotIn("AMBIGUOUS/call_id", header)
            self.assertNotIn("server --watch", header)
            log = app.query_one("#terminal-output", RichLog)
            await self._wait_for_transcript(pilot, log)
            rendered = "\n".join(line.text for line in log.lines)
            self.assertIn("/work/repository $ server --watch", rendered)
            self.assertIn("OUT │ line 0", rendered)
            self.assertIn("ERR │ line 20", rendered)
            self.assertIn("line 20", rendered)
            self.assertNotRegex(rendered, r"\d{2}:\d{2}:\d{2}")

            await pilot.press("enter")
            log.scroll_to(y=5, animate=False, immediate=True)
            await pilot.pause()
            previous_scroll = log.scroll_y
            selected = app.selected_session
            await pilot.press("j")
            self.assertGreaterEqual(log.scroll_y, previous_scroll)
            self.assertIs(app.selected_session, selected)
            await pilot.press("k")
            self.assertIs(app.selected_session, selected)
            app.follow = False
            refreshed = make_snapshot(1)
            refreshed.sessions[0].terminal_sessions = [
                replace(
                    snapshot.sessions[0].terminal_sessions[0],
                    chunks=chunks
                    + (TerminalChunk("source-new", 99.0, text="new line\n", sequence=99),),
                )
            ]
            app._apply_snapshot(refreshed)
            await pilot.pause()

            self.assertEqual(log.scroll_y, previous_scroll)
            self.assertIs(app.focused, log)
            await pilot.press("/")
            self.assertTrue(app.query_one("#terminal-search", Input).has_focus)
            await pilot.press("l", "i", "n", "e", "enter")
            self.assertEqual(app.query_one("#terminal-search", Input).value, "line")
            self.assertIn("匹配 1/", str(app.query_one("#terminal-header", Static).render()))
            first_match_scroll = log.scroll_y
            await pilot.press("n")
            self.assertGreaterEqual(log.scroll_y, first_match_scroll)
            header = app.query_one("#terminal-header", Static)
            self.assertIn("匹配 2/", str(header.render()))
            await pilot.press("N")
            self.assertIn("匹配 1/", str(header.render()))
            await pilot.press("n", "shift+n")
            self.assertIn("匹配 1/", str(header.render()))

    async def test_terminal_tab_only_shows_current_background_processes(self) -> None:
        snapshot = make_snapshot(1)
        running = TerminalSessionSummary(
            "running-terminal",
            process_id="777",
            command="npm run dev",
            cwd="/workspace-a",
            status="running",
            process_active=True,
            capability=TerminalCapability.POLL_TRANSCRIPT,
            chunks=(TerminalChunk("running", 1.0, text="ready\n"),),
        )
        completed = TerminalSessionSummary(
            "completed-terminal",
            process_id="778",
            command="pytest",
            status="completed",
            capability=TerminalCapability.FINAL_TRANSCRIPT,
            chunks=(TerminalChunk("completed", 1.0, text="passed\n"),),
        )
        stale = replace(running, terminal_id="stale-terminal", process_id="779", stale=True)
        unconfirmed = replace(
            running,
            terminal_id="unconfirmed-terminal",
            process_id="780",
            process_active=False,
        )
        snapshot.sessions[0].terminal_sessions = [completed, running, stale, unconfirmed]
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.press("3")
            await pilot.pause()

            table = app.query_one("#terminal-list", DataTable)
            self.assertEqual(table.row_count, 1)
            header = str(app.query_one("#terminal-header", Static).render())
            self.assertIn("正在执行", header)
            self.assertNotIn("npm run dev", header)
            self.assertNotIn("pytest", header)
            log = app.query_one("#terminal-output", RichLog)
            await self._wait_for_transcript(pilot, log)
            rendered = "\n".join(line.text for line in log.lines)
            self.assertIn("/workspace-a $ npm run dev", rendered)
            self.assertIn("TTY │ ready", rendered)
            self.assertNotIn("passed", rendered)

            refreshed = make_snapshot(1)
            refreshed.sessions[0].terminal_sessions = [
                replace(running, status="completed", exit_code=0)
            ]
            app._apply_snapshot(refreshed)
            await pilot.pause()

            self.assertEqual(table.row_count, 0)
            self.assertIn(
                "当前没有运行中的后台进程",
                str(app.query_one("#terminal-header", Static).render()),
            )
            self.assertIn(
                "当前没有运行中的后台进程",
                "\n".join(line.text for line in app.query_one("#terminal-output", RichLog).lines),
            )

    async def test_terminal_prompt_keeps_complete_long_command_on_narrow_screen(self) -> None:
        snapshot = make_snapshot(1)
        command = (
            "python -m worker --config /workspace-a/config/production.toml "
            "--queue background-jobs --concurrency 12 --log-level debug"
        )
        snapshot.sessions[0].terminal_sessions = [
            TerminalSessionSummary(
                "terminal-long-command",
                process_id="777",
                command=command,
                cwd="/workspace-a",
                status="running",
                process_active=True,
                capability=TerminalCapability.POLL_TRANSCRIPT,
                chunks=(TerminalChunk("running", 1.0, text="ready\n"),),
            )
        ]
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(72, 24)) as pilot:
            await pilot.press("3")
            await pilot.pause()

            log = app.query_one("#terminal-output", RichLog)
            self.assertTrue(log.wrap)
            await self._wait_for_transcript(pilot, log)
            rendered = "\n".join(line.text for line in log.lines)
            visible = "\n".join(
                log.render_line(row).text.rstrip() for row in range(log.size.height)
            )
            self.assertIn(f"/workspace-a $ {command}", rendered.replace("\n", ""))
            self.assertNotIn("…", rendered)
            self.assertIn("/workspace-a $ python -m worker --config", visible)
            self.assertIn("/workspace-a/config/production.toml --queue background-jobs", visible)
            self.assertIn("--concurrency 12 --log-level debug", visible)
            self.assertIn("TTY │ ready", visible)
            self.assertLessEqual(log.virtual_size.height, log.size.height)

    async def test_terminal_reflows_after_hidden_tab_and_resize(self) -> None:
        snapshot = make_snapshot(1)
        command = "python -m worker --config /workspace-a/config.toml"
        snapshot.sessions[0].terminal_sessions = [
            TerminalSessionSummary(
                "terminal-reflow",
                root_call_id="call-reflow",
                process_id="17",
                command=command,
                cwd="/workspace-a",
                status="running",
                process_active=True,
                capability=TerminalCapability.POLL_TRANSCRIPT,
                chunks=(TerminalChunk("chunk-1", 10.0, "stdout", "ready\n", 1),),
            )
        ]
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            await pilot.press("3")
            await pilot.pause(0.1)
            log = app.query_one("#terminal-output", RichLog)
            visible = "\n".join(log.render_line(row).text for row in range(log.size.height))
            self.assertIn("python -m worker --config", visible)
            self.assertGreaterEqual(log.virtual_size.width, 24)

            await pilot.resize_terminal(50, 20)
            await pilot.pause(0.1)
            await pilot.resize_terminal(120, 30)
            await pilot.pause(0.1)
            visible = "\n".join(log.render_line(row).text for row in range(log.size.height))
            self.assertIn("python -m worker --config", visible)
            self.assertIn("OUT │ ready", visible)
            self.assertGreaterEqual(log.virtual_size.width, 24)
