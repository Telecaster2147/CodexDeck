"""Polling, live session navigation and inspector updates."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from textual.css.query import NoMatches
from textual.widgets import ListView, RichLog, Static

from codexdeck.codex.thread_relations import ThreadRelation
from codexdeck.models import (
    AttentionRequest,
    AttentionState,
    AxisCompleteness,
    CurrentOperationSummary,
    FailureInfo,
    LifecycleState,
    NetworkEvidence,
    NetworkState,
    NormalizedEvent,
    RecoveryState,
    SessionCompleteness,
)
from codexdeck.presentation.tui.textual_app import (
    CodexDeckApp,
    NavigationItem,
    SampleCompleted,
    SessionInspector,
    session_hidden_label,
    session_marker,
    session_status,
)
from codexdeck.state_machine import SessionStateMachine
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

    async def test_navigation_hides_exited_and_confirmed_background_sessions(self) -> None:
        snapshot = make_snapshot(3)
        foreground, background, exited = snapshot.sessions
        foreground.process.process_group_id = 1000
        foreground.process.foreground_process_group_id = 1000
        foreground.process.terminal = "pts/1"
        background.process.process_group_id = 1001
        background.process.foreground_process_group_id = 2001
        background.process.terminal = "pts/2"
        exited.process_exited = True
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            rows = [item for item in app.query(NavigationItem) if item.kind == "session"]
            header = str(app.query_one("#app-header", Static).render())

            self.assertEqual([item.session_key for item in rows], [foreground.key])
            self.assertEqual(app.selected_session.key, foreground.key)
            self.assertIn("会话 1", header)
            self.assertIn("已隐藏 2", header)
            self.assertIn("仅显示活跃会话", header)

            await pilot.press("h")
            await pilot.pause()
            rows = [item for item in app.query(NavigationItem) if item.kind == "session"]
            rendered_rows = [str(item.query_one(Static).render()) for item in rows]
            header = str(app.query_one("#app-header", Static).render())

            self.assertEqual(len(rows), 3)
            self.assertEqual(rows[0].session_key, foreground.key)
            self.assertTrue(any("后台运行" in row for row in rendered_rows))
            self.assertTrue(any("已退出" in row for row in rendered_rows))
            self.assertIn("显示全部", header)

            hidden_row = next(item for item in rows if item.session_key == background.key)
            app.query_one("#session-list", ListView).index = list(
                app.query_one("#session-list", ListView).children
            ).index(hidden_row)
            app._select_item(hidden_row)
            self.assertEqual(app.selected_session.key, background.key)

            await pilot.press("h")
            await pilot.pause()
            rows = [item for item in app.query(NavigationItem) if item.kind == "session"]
            self.assertEqual([item.session_key for item in rows], [foreground.key])
            self.assertEqual(app.selected_session.key, foreground.key)

    async def test_exited_parent_does_not_reappear_above_live_agent(self) -> None:
        snapshot = make_snapshot(3)
        parent, child, grandchild = snapshot.sessions
        child.process.thread_relation = ThreadRelation(parent_id=parent.session_id, kind="subagent")
        grandchild.process.thread_relation = ThreadRelation(
            parent_id=child.session_id, kind="subagent",
        )
        grandchild.attention_request = AttentionRequest(AttentionState.APPROVAL)
        grandchild.attention = AttentionState.APPROVAL
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            parent.process_exited = True
            app._apply_snapshot(snapshot)
            await pilot.pause()
            rows = [item for item in app.query(NavigationItem) if item.kind == "session"]
            self.assertEqual([item.session_key for item in rows], [child.key])

            await pilot.press("]")
            self.assertIs(app.selected_session, grandchild)
            rows = [item for item in app.query(NavigationItem) if item.kind == "session"]
            self.assertEqual([item.session_key for item in rows], [child.key, grandchild.key])

            await pilot.press("h")
            rows = [item for item in app.query(NavigationItem) if item.kind == "session"]
            self.assertIn(parent.key, [item.session_key for item in rows])

    async def test_refresh_preserves_log_scroll_focus_and_navigation_widgets(self) -> None:
        snapshot = make_snapshot(1)
        snapshot.sessions[0].events = [
            NormalizedEvent(float(index), "WARNING", f"Event {index}", "detail")
            for index in range(80)
        ]
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(120, 24)) as pilot:
            await pilot.pause()
            log = app.query_one("#activity-panel", RichLog)
            log.focus()
            log.scroll_to(y=8, animate=False, immediate=True)
            await pilot.pause()
            self.assertFalse(log.is_vertical_scroll_end)
            previous_scroll_y = log.scroll_y
            previous_navigation = tuple(app.query(NavigationItem))

            refreshed = make_snapshot(1)
            refreshed.sessions[0].events = [
                NormalizedEvent(float(index), "WARNING", f"Event {index}", "detail")
                for index in range(81)
            ]
            app._apply_snapshot(refreshed)
            await pilot.pause()

            self.assertEqual(log.scroll_y, previous_scroll_y)
            self.assertIs(app.focused, log)
            self.assertEqual(tuple(app.query(NavigationItem)), previous_navigation)
            self.assertFalse(log.is_vertical_scroll_end)

            await pilot.resize_terminal(100, 24)
            await pilot.pause(0.1)
            self.assertEqual(log.scroll_x, 0)
            self.assertEqual(log.scroll_y, previous_scroll_y)
            self.assertFalse(log.show_horizontal_scrollbar)
            self.assertFalse(log.is_vertical_scroll_end)

            log.scroll_end(animate=False, immediate=True, x_axis=False)
            await pilot.pause()
            self.assertTrue(log.is_vertical_scroll_end)
            await pilot.resize_terminal(96, 24)
            await pilot.pause(0.1)
            self.assertEqual(log.scroll_x, 0)
            self.assertTrue(log.is_vertical_scroll_end)

    async def test_activity_reflows_after_hidden_update_and_resize(self) -> None:
        snapshot = make_snapshot(1)
        snapshot.sessions[0].events = [
            NormalizedEvent(
                float(index),
                "WARNING",
                f"Visible activity event {index}",
                "detail remains readable after layout changes",
            )
            for index in range(20)
        ]
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            log = app.query_one("#activity-panel", RichLog)

            await pilot.press("2")
            await pilot.pause()
            refreshed = make_snapshot(1)
            refreshed.sessions[0].events = [
                *snapshot.sessions[0].events,
                NormalizedEvent(
                    21.0,
                    "WARNING",
                    "Visible activity event 21",
                    "latest hidden-tab update",
                ),
            ]
            app._apply_snapshot(refreshed)
            await pilot.pause()

            await pilot.press("1")
            await pilot.pause()
            visible = "\n".join(log.render_line(row).text for row in range(log.size.height))
            self.assertIn("Visible activity event 21", visible)

            await pilot.resize_terminal(50, 20)
            await pilot.pause(0.1)
            await pilot.resize_terminal(120, 30)
            await pilot.pause(0.1)
            visible = "\n".join(log.render_line(row).text for row in range(log.size.height))
            self.assertIn("事件", visible)
            self.assertIn("Visible activity event 21", visible)
            self.assertNotEqual(
                {line.strip() for line in visible.splitlines() if line.strip()},
                {"..."},
            )

    async def test_session_row_and_health_refresh_in_place(self) -> None:
        snapshot = make_snapshot(1)
        session = snapshot.sessions[0]
        session.lifecycle = LifecycleState.WAITING_RESPONSE
        session.phase = "请求已发送"
        session.alert = "PRE_REQUEST_STALL"
        session.alert_level = "警告"
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(120, 24)) as pilot:
            await pilot.pause()
            row = next(item for item in app.query(NavigationItem) if item.kind == "session")
            runtime = app.query_one("#health-strip", Static)
            previous_navigation = tuple(app.query(NavigationItem))
            self.assertIn("请求已发送", str(row.query_one(Static).render()))
            self.assertIn("gpt-test", str(runtime.render()))
            self.assertEqual(session_marker(session)[0], "△")

            refreshed = make_snapshot(1)
            refreshed_session = refreshed.sessions[0]
            refreshed_session.lifecycle = LifecycleState.GENERATING
            refreshed_session.phase = "模型正在生成"
            refreshed_session.process.model = "gpt-refreshed"
            app._apply_snapshot(refreshed)
            await pilot.pause()

            self.assertIn("模型正在生成", str(row.query_one(Static).render()))
            self.assertNotIn("等待警告", str(row.query_one(Static).render()))
            self.assertIn("gpt-refreshed", str(runtime.render()))
            self.assertEqual(tuple(app.query(NavigationItem)), previous_navigation)

    async def test_session_row_shows_readable_status_details(self) -> None:
        snapshot = make_snapshot(2)
        reconnecting, failed = snapshot.sessions
        reconnecting.recovery = RecoveryState.RECONNECTING
        reconnecting.current_operation = CurrentOperationSummary(
            "recovery",
            "响应流正在重连",
            'stream disconnected - retrying sampling request (1/4 in 1s)... {"id":"CALL"}',
        )
        failed.lifecycle = LifecycleState.FAILED
        failed.current_operation = CurrentOperationSummary(
            "failure", "失败", '{"error":{"message":"请求超时","code":"timeout"}}'
        )
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(120, 24)) as pilot:
            await pilot.pause()
            rows = {
                item.session_key: str(item.query_one(Static).render())
                for item in app.query(NavigationItem)
                if item.kind == "session"
            }
            self.assertIn("[重连] 重试 1/4", rows[reconnecting.key])
            self.assertIn("[出错] 请求超时", rows[failed.key])
            self.assertTrue(all("{" not in row for row in rows.values()))

    async def test_session_row_clears_completion_when_next_turn_progress_arrives(self) -> None:
        snapshot = make_snapshot(1)
        process = snapshot.sessions[0].process
        network = NetworkEvidence(NetworkState.IDLE)
        machine = SessionStateMachine(900)
        machine.ingest(
            "session",
            [
                NormalizedEvent(10, "TURN_STARTED", "开始", turn_id="TURN_A", source_id="start"),
                NormalizedEvent(
                    11, "TURN_COMPLETED", "完成", turn_id="TURN_A", source_id="complete"
                ),
            ],
        )
        snapshot.instances[0].sessions[0] = machine.derive("session", process, network, 11)
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(120, 24)) as pilot:
            row = next(item for item in app.query(NavigationItem) if item.kind == "session")
            self.assertIn("✓", str(row.query_one(Static).render()))

            machine.ingest(
                "session",
                [NormalizedEvent(12, "TOOL_RUNNING", "执行", turn_id="TURN_B", source_id="tool")],
            )
            refreshed = make_snapshot(1)
            refreshed.instances[0].sessions[0] = machine.derive("session", process, network, 12)
            app._apply_snapshot(refreshed)
            await pilot.pause()

            rendered = str(row.query_one(Static).render())
            self.assertNotIn("✓", rendered)
            self.assertIn("执行中", rendered)

    async def test_sample_result_and_collector_error_follow_publication_lifecycle(self) -> None:
        snapshot = make_snapshot(1)
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(120, 24)) as pilot:
            refreshed = make_snapshot(1)
            refreshed.sessions[0].process.model = "gpt-worker-result"
            app.post_message(SampleCompleted(refreshed))
            await pilot.pause()

            self.assertIs(app.snapshot, refreshed)
            self.assertIn(
                "gpt-worker-result",
                str(app.query_one("#health-strip", Static).render()),
            )
            app._show_collector_error("socket probe failed")
            await app._clock_tick()
            self.assertIn(
                "状态更新遇到问题",
                str(app.query_one("#status-line", Static).render()),
            )

            app._finish_sample(snapshot, "")
            await pilot.pause()
            self.assertNotIn(
                "COLLECTOR ERROR",
                str(app.query_one("#status-line", Static).render()),
            )

    def test_session_status_and_markers_preserve_live_phase(self) -> None:
        session = make_snapshot(1).sessions[0]
        session.phase = "模型正在生成"
        session.alert = "PRE_REQUEST_STALL"
        session.alert_level = "警告"

        self.assertEqual(session_status(session), "模型正在生成")
        self.assertEqual(session_marker(session)[0], "△")

        session.alert = None
        session.alert_level = ""
        session.lifecycle = LifecycleState.COMPACTING
        session.phase = "正在压缩上下文"

        self.assertEqual(session_status(session), "正在压缩上下文")
        self.assertEqual(session_marker(session)[0], "C")

        session.lifecycle = LifecycleState.RUNNING_TOOL
        session.phase = "工具正在运行"
        session.current_operation = CurrentOperationSummary(
            "write",
            "写入文件",
            "workspace-a/result.txt",
        )

        self.assertEqual(session_status(session), "工具正在运行 · 写入文件")

        session.protocol_uncertain = True
        session.phase = "协议状态不确定"
        self.assertEqual(session_status(session), "状态更新中")
        self.assertEqual(session_marker(session)[0], "~")

        session.protocol_uncertain = False
        session.phase = "工具正在运行"
        previous_marker = session_marker(session)
        session.completeness = SessionCompleteness(
            lifecycle=AxisCompleteness("lifecycle", complete=False)
        )
        self.assertEqual(
            session_status(session),
            "工具正在运行 · 写入文件",
        )
        self.assertEqual(session_marker(session), previous_marker)

    def test_state_symbols_remain_distinct_without_color(self) -> None:
        session = make_snapshot(1).sessions[0]
        session.attention = AttentionState.APPROVAL
        session.attention_request = AttentionRequest(AttentionState.APPROVAL)
        self.assertEqual(session_marker(session)[0], "?")

        session.attention_request = None
        session.current_failure = FailureInfo("failure", "failed")
        self.assertEqual(session_marker(session)[0], "×")

        session.current_failure = None
        session.recovery = RecoveryState.RECONNECTING
        self.assertEqual(session_marker(session)[0], "↻")

        session.recovery = RecoveryState.NONE
        session.network.state = NetworkState.STALLED
        self.assertEqual(session_marker(session)[0], "!")

        session.process_exited = True
        session.events.append(NormalizedEvent(30.0, "SESSION_CLOSED", "会话已由 /new 关闭"))
        self.assertEqual(session_hidden_label(session), "已关闭")
