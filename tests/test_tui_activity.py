"""Timeline, diagnostics and user notices."""

from __future__ import annotations

import io
import json
import unittest
from dataclasses import replace

from rich.console import Console
from textual.widgets import Static, Tabs

from codexdeck.models import (
    AttentionRequest,
    AttentionState,
    AxisCompleteness,
    CompactionSummary,
    DiagnosisFinding,
    FailureInfo,
    NetworkEvidence,
    NetworkState,
    NormalizedEvent,
    SessionCompleteness,
    TokenUsageSummary,
    UnparsedPayload,
)
from codexdeck.presentation.tui.diagnosis import (
    _diagnosis_details_renderable,
    _diagnosis_renderable,
)
from codexdeck.presentation.tui.textual_app import (
    CodexDeckApp,
    _timeline_line,
    timeline_entries,
    user_notice,
)
from tests.test_tui import FakeEngine, _kind, make_snapshot, render_plain


class ActivityTests(unittest.IsolatedAsyncioTestCase):
    """Timeline, diagnostics and user notices."""

    def test_unparsed_trace_hides_internal_identity_and_raw_object(self) -> None:
        line = _timeline_line(
            NormalizedEvent(
                10.0,
                "UNPARSED_PAYLOAD",
                "未识别协议数据",
                "event_msg:future · 80 chars · abcdef1234",
                unparsed=UnparsedPayload(
                    "event_msg:future",
                    80,
                    "abcdef1234567890",
                    '{"token":"[REDACTED]"}',
                ),
            )
        )

        self.assertIn("提示", render_plain(line))
        self.assertNotIn("event_msg:future", render_plain(line))
        self.assertNotIn("abcdef1234", render_plain(line))
        self.assertNotIn("REDACTED", render_plain(line))

    def test_plan_trace_visualizes_step_state(self) -> None:
        line = _timeline_line(
            NormalizedEvent(
                10.0,
                "PLAN_UPDATED",
                "计划已更新",
                metadata={
                    "plan": [
                        {"step": "解析 rollout 增量", "status": "completed"},
                        {"step": "刷新 Activity", "status": "in_progress"},
                    ]
                },
            )
        )

        self.assertIn("✓ 解析 rollout 增量", render_plain(line))
        self.assertIn("解析 rollout 增量", render_plain(line))
        self.assertIn("→ 刷新 Activity", render_plain(line))
        self.assertNotIn("{'step'", render_plain(line))

    def test_manual_compact_trace_shows_context_evidence(self) -> None:
        line = _timeline_line(
            NormalizedEvent(
                10.0,
                "COMPACTING",
                "正在压缩上下文",
                "检测到手动 compact 任务",
                metadata={
                    "trigger": "manual",
                    "context_tokens": 216_402,
                    "context_window": 353_400,
                    "auto_compact_token_limit": 220_000,
                },
            )
        )

        self.assertIn("压缩", render_plain(line))
        self.assertIn("COMPACT", render_plain(_timeline_line(
            NormalizedEvent(
                10.0,
                "COMPACTING",
                "正在压缩上下文",
                "检测到手动 compact 任务",
                metadata={"trigger": "manual"},
            ),
            language="en",
        )))
        self.assertIn("手动 compact", render_plain(line))
        self.assertIn("216,402 / 353,400", render_plain(line))
        self.assertIn("61.2%", render_plain(line))
        self.assertIn("216,402 / 220,000", render_plain(line))
        self.assertIn("98.4%", render_plain(line))
        self.assertIn("剩余 3,598", render_plain(line))

    def test_diagnosis_keeps_conclusion_and_hides_repeated_capacity(self) -> None:
        snapshot = make_snapshot(1)
        instance = snapshot.instances[0]
        instance.auto_compact_token_limit = 220_000
        instance.auto_compact_config_source = "config.toml"
        session = instance.sessions[0]
        session.token_usage = TokenUsageSummary(
            context_tokens=216_402,
            context_window=353_400,
        )

        output = io.StringIO()
        console = Console(width=120, file=output, color_system=None)
        session.diagnosis = [DiagnosisFinding("info", "模型正在生成", "正常进展")]
        console.print(_diagnosis_renderable(session, instance))
        rendered = output.getvalue()

        self.assertIn("诊断结论", rendered)
        self.assertIn("证据属性  推导", rendered)
        self.assertIn("置信度 中", rendered)
        self.assertIn("完整度 完整", rendered)
        self.assertIn("数据质量", rendered)
        self.assertIn("源终端定位", rendered)
        self.assertIn("定位线索不足", rendered)
        self.assertIn("PID", rendered)
        self.assertNotIn("自动 compact 边界", rendered)
        self.assertNotIn("config.toml", rendered)
        self.assertNotIn("历史趋势", rendered)
        self.assertNotIn("15m", rendered)
        self.assertNotIn("p50", rendered)
        detail_count, _ = _diagnosis_details_renderable(session, instance)
        self.assertEqual(detail_count, 0)

    def test_diagnosis_details_show_full_redacted_unknown_payload(self) -> None:
        snapshot = make_snapshot(1)
        session = snapshot.sessions[0]
        full_payload = '{"detail":"' + "x" * 400 + '","token":"[REDACTED]"}'
        session.events = [
            NormalizedEvent(
                10.0,
                "UNPARSED_PAYLOAD",
                "event_msg:future_protocol_event",
                source="rollout",
                source_id="rollout:42",
                complete=False,
                metadata={"diagnostic_payload": full_payload},
                unparsed=UnparsedPayload(
                    "event_msg:future_protocol_event",
                    len(full_payload),
                    "a" * 64,
                    full_payload[:240],
                    True,
                ),
            )
        ]

        count, details = _diagnosis_details_renderable(session, snapshot.instances[0])
        rendered = render_plain(details, width=160)

        self.assertEqual(count, 1)
        self.assertIn("完整脱敏 payload", rendered)
        self.assertIn("x" * 300, "".join(rendered.splitlines()))
        self.assertIn("[REDACTED]", rendered)

    def test_diagnosis_details_show_ingress_backlog_and_gap(self) -> None:
        snapshot = make_snapshot(1)
        instance = snapshot.instances[0]
        session = instance.sessions[0]
        session.process.rollout_path = "/workspace-a/rollout.jsonl"
        instance.rollout_activity = [
            {
                "path": session.process.rollout_path,
                "backlog_bytes": 4096,
                "backlog_records_lower_bound": 2,
                "backlog_age_seconds": 1.5,
                "budget_exceeded": True,
                "gap_count": 1,
                "skipped_bytes": 300000,
                "gap_reason": "oversize_jsonl_record",
            }
        ]

        count, details = _diagnosis_details_renderable(session, instance)
        rendered = render_plain(details)

        self.assertGreater(count, 0)
        self.assertIn("Rollout 入口", rendered)
        self.assertIn("积压记录下界  2", rendered)
        self.assertIn("oversize_jsonl_record", rendered)

    def test_diagnosis_details_label_truncated_unknown_payload(self) -> None:
        snapshot = make_snapshot(1)
        session = snapshot.sessions[0]
        session.events = [
            NormalizedEvent(
                10.0,
                "UNPARSED_PAYLOAD",
                "event_msg:future_protocol_event",
                metadata={
                    "diagnostic_payload": '{"detail":"retained"}',
                    "diagnostic_payload_dropped_chars": 5904,
                },
                unparsed=UnparsedPayload(
                    "event_msg:future_protocol_event", 10_000, "a" * 64, "preview", True
                ),
            )
        ]

        _, details = _diagnosis_details_renderable(session, snapshot.instances[0])
        rendered = render_plain(details, width=160)
        self.assertIn("已截断，省略 5904 chars", rendered)
        self.assertIn("retained", rendered)

    def test_derived_tool_boundaries_are_not_protocol_anomalies(self) -> None:
        snapshot = make_snapshot(1)
        session = snapshot.sessions[0]
        session.events = [
            NormalizedEvent(
                10.0,
                "TOOL_RUNNING",
                "exec_command",
                source="rollout",
                source_id="tool-start",
                derived=True,
                complete=False,
            ),
            NormalizedEvent(
                11.0,
                "TOOL_COMPLETED",
                "exec_command",
                source="rollout",
                source_id="tool-complete",
                derived=True,
                complete=False,
            ),
        ]

        summary = render_plain(_diagnosis_renderable(session, snapshot.instances[0]))
        detail_count, _ = _diagnosis_details_renderable(session, snapshot.instances[0])

        self.assertNotIn("不完整协议事件", summary)
        self.assertEqual(detail_count, 0)

    def test_user_notice_hides_internal_completeness_and_explains_actual_delay(self) -> None:
        snapshot = make_snapshot(1)
        session = snapshot.sessions[0]
        session.completeness = SessionCompleteness(
            lifecycle=AxisCompleteness("lifecycle", complete=False),
        )
        self.assertEqual(user_notice(session), "")
        session.observation = replace(session.observation, collector_stale=True)
        self.assertIn("监测异常", user_notice(session))
        self.assertNotIn("证据", user_notice(session))

    async def test_concise_action_notice_clears_after_progress_without_audit_details(self) -> None:
        snapshot = make_snapshot(1)
        snapshot.sessions[0].attention_request = AttentionRequest(AttentionState.APPROVAL)
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            notice = app.query_one("#session-notice", Static)
            self.assertTrue(notice.display)
            self.assertIn("回到 Codex", str(notice.render()))
            app._apply_snapshot(make_snapshot(1))
            await pilot.pause()
            self.assertFalse(notice.display)
            self.assertEqual(len(app.query("#diagnosis-panel")), 0)

    def test_user_notice_reports_failure_and_connection_stall_in_plain_language(self) -> None:
        session = make_snapshot(1).sessions[0]
        session.current_failure = FailureInfo("api", "internal failure detail")
        self.assertIn("查看并重试", user_notice(session))
        self.assertNotIn("internal failure detail", user_notice(session))
        session.current_failure = None
        session.network = NetworkEvidence(NetworkState.STALLED)
        self.assertIn("检查网络", user_notice(session))

    async def test_regular_user_view_has_no_diagnosis_audit_page(self) -> None:
        snapshot = make_snapshot(1)
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            self.assertEqual(len(app.query("#diagnosis-panel")), 0)
            self.assertEqual(len(app.query("#diagnosis-details")), 0)
            await pilot.press("2")
            self.assertEqual(app.query_one("#detail-tabs", Tabs).active, "terminal-tab")
            self.assertEqual(len(app.query_one("#detail-tabs", Tabs).query("Tab")), 2)
            await pilot.press("1", "3")
            self.assertEqual(app.query_one("#detail-tabs", Tabs).active, "terminal-tab")
            await pilot.press("1")
            self.assertEqual(app.query_one("#detail-tabs", Tabs).active, "activity-tab")

    def test_timeline_restores_trimmed_compact_from_summary(self) -> None:
        session = make_snapshot(1).sessions[0]
        session.events = []
        session.compactions = [
            CompactionSummary(
                started_at=10.0,
                completed_at=70.0,
                trigger="manual",
                context_tokens=216_402,
                context_window=353_400,
                turn_id="compact-turn",
            )
        ]

        entries = timeline_entries(session)

        self.assertEqual(
            [entry["kind"] for entry in entries],
            ["COMPACTING", "COMPACT_COMPLETED"],
        )

    def test_active_compact_edges_remain_visible_until_success_terminal(self) -> None:
        session = make_snapshot(1).sessions[0]
        session.events = [
            NormalizedEvent(10, "COMPACT_REQUESTED", "requested", turn_id="turn"),
            NormalizedEvent(11, "COMPACTING", "running", turn_id="turn"),
        ]
        session.compactions = [
            CompactionSummary(
                operation_id="operation",
                status="running",
                requested_at=10,
                started_at=11,
                trigger="manual",
                turn_id="turn",
            )
        ]
        self.assertEqual(
            [entry.kind for entry in timeline_entries(session)],
            ["COMPACT_REQUESTED", "COMPACTING"],
        )

        session.events.append(NormalizedEvent(12, "COMPACT_FAILED", "failed", turn_id="turn"))
        session.compactions[0] = CompactionSummary(
            operation_id="operation",
            status="failed",
            requested_at=10,
            started_at=11,
            failed_at=12,
            trigger="manual",
            turn_id="turn",
        )
        self.assertEqual(
            [entry.kind for entry in timeline_entries(session)],
            ["COMPACT_REQUESTED", "COMPACTING", "COMPACT_FAILED"],
        )

    def test_tool_output_hides_serialized_and_summarizes_background_wait(self) -> None:
        line = _timeline_line(
            NormalizedEvent(
                10.0,
                "TOOL_COMPLETED",
                "工具完成",
                metadata={
                    "arguments": '{"query":"session events","count":2}',
                    "output": '{"status":"completed","result":"two matching sessions"}',
                },
            ),
        )
        rendered = render_plain(line)
        self.assertNotIn("session events", rendered)
        self.assertNotIn("two matching sessions", rendered)
        self.assertNotIn('{"status"', rendered)

        background = _timeline_line(
            NormalizedEvent(
                11.0,
                "TOOL_COMPLETED",
                "工具已返回",
                metadata={
                    "background_running": True,
                    "background_cell_id": "199",
                    "background_wait_seconds": 10.0,
                    "background_output_empty": True,
                    "output": "",
                },
            ),
        )
        background_rendered = render_plain(background)
        self.assertIn("后台", background_rendered)
        self.assertIn("cell 199 · 已等待 10.0s · 暂无新输出", background_rendered)
        self.assertNotIn("Wall time", background_rendered)
        self.assertNotIn("Output:", background_rendered)
        self.assertIn("TASK", render_plain(_timeline_line(
            NormalizedEvent(
                11.0,
                "TOOL_COMPLETED",
                "工具已返回",
                metadata={
                    "background_running": True,
                    "background_cell_id": "199",
                    "background_wait_seconds": 10.0,
                    "background_output_empty": True,
                },
            ),
            language="en",
        )))

    def test_activity_shows_retry_attempt_and_structured_error_message(self) -> None:
        retry = NormalizedEvent(
            10.0,
            "RECONNECTING",
            "响应流正在重连",
            'run_turn{thread_id="THREAD"}: stream disconnected - retrying sampling request '
            '(2/5 in 1s)... {"transport":"websocket"}',
        )
        failure = NormalizedEvent(
            11.0,
            "TURN_FAILED",
            "Turn 失败",
            'HTTP 503: {"error":{"message":"上游服务暂不可用","code":"server_error"}}',
        )
        for event, expected in ((retry, "重试 2/5"), (failure, "上游服务暂不可用")):
            with self.subTest(event=event.kind):
                rendered = render_plain(_timeline_line(event))
                self.assertIn(expected, rendered)
                self.assertNotIn("{", rendered)
                self.assertNotIn("THREAD", rendered)
                self.assertNotIn("server_error", rendered)

    def test_activity_displays_capacity_message_from_error_envelopes(self) -> None:
        message = "The selected model is at capacity. Please try a different model."
        payload = json.dumps({"error": {"message": message, "code": "capacity"}})
        for detail in (
            f"HTTP 503: {json.dumps({'response': {'body': payload}})}",
            f"SSE event: {{\"response\":{{\"error\":{{\"message\":{json.dumps(message)},…",
            f"```json\n{payload}\n```",
        ):
            with self.subTest(detail=detail):
                rendered = render_plain(
                    _timeline_line(NormalizedEvent(10.0, "TURN_FAILED", "模型调用失败", detail))
                )
                self.assertIn(message, rendered)
                self.assertNotIn("{", rendered)
                self.assertNotIn("HTTP 503", rendered)
                self.assertNotIn("SSE event", rendered)

        retry = NormalizedEvent(
            11.0,
            "RECONNECTING",
            "响应流正在重连",
            "stream disconnected - retrying sampling request (2/5 in 1s)...",
            failure=FailureInfo("capacity", "正在重连", payload),
        )
        rendered = render_plain(_timeline_line(retry))
        self.assertIn("重试 2/5", rendered)
        self.assertIn(message, rendered)
        self.assertNotIn("{", rendered)

        real_retry = (
            'handle_response_stream_error{request=Sampling}: '
            'stream disconnected - retrying sampling request (1/5 in 347.995385398s)... '
            'turn_id=TURN_ID retries=1 max_retries=5 '
            'sampling_error=Selected model is at capacity. Please try a different model.'
        )
        rendered = render_plain(
            _timeline_line(NormalizedEvent(12.0, "RECONNECTING", "响应流正在重连", real_retry))
        )
        self.assertIn("重试 1/5", rendered)
        self.assertIn("Selected model is at capacity. Please try a different model.", rendered)
        self.assertNotIn("{", rendered)

        tracing_only = (
            'session_loop{thread_id=THREAD}:submission_dispatch{otel.name="op.dispatch.turn_input"}'
        )
        rendered = render_plain(
            _timeline_line(
                NormalizedEvent(13.0, "EVENT", "响应流正在重连", tracing_only)
            )
        )
        self.assertNotIn("session_loop", rendered)
        self.assertNotIn("thread_id", rendered)
        raw_retry = replace(retry, detail=f"{retry.detail} {payload}", failure=None)
        self.assertIn(message, render_plain(_timeline_line(raw_retry)))

    def test_retry_reason_metadata_survives_long_log_prefix(self) -> None:
        event = NormalizedEvent(
            10.0,
            "RECONNECTING",
            "响应流正在重连",
            "long tracing prefix",
            metadata={"retry_reason": "Selected model is at capacity. Please try a different model."},
        )
        rendered = render_plain(_timeline_line(event))
        self.assertIn("Selected model is at capacity. Please try a different model.", rendered)
        self.assertNotIn("long tracing prefix", rendered)

    def test_tool_orchestration_source_is_replaced_by_call_summary(self) -> None:
        script = (
            'const result = await tools.exec_command({"cmd":"uv run tests"});\ntext(result.output);'
        )
        line = _timeline_line(
            NormalizedEvent(
                10.0,
                "TOOL_RUNNING",
                "工具正在运行",
                metadata={
                    "command": "uv run tests",
                    "arguments": script,
                    "nested_tools": ["exec_command"],
                },
            )
        )

        self.assertIn("调用", render_plain(line))
        self.assertIn("exec_command", render_plain(line))
        self.assertNotIn("const result", render_plain(line))
        self.assertNotIn("await tools", render_plain(line))
        self.assertIn("CALLS", render_plain(_timeline_line(
            NormalizedEvent(
                10.0,
                "TOOL_RUNNING",
                "工具正在运行",
                metadata={"command": "uv run tests", "nested_tools": ["exec_command"]},
            ),
            language="en",
        )))

    def test_activity_filters_noise_and_tool_output(self) -> None:
        session = make_snapshot(1).sessions[0]
        session.events = [
            NormalizedEvent(1.0, "REASONING_SUMMARY", "推理摘要"),
            NormalizedEvent(2.0, "MODEL_PROGRESS", "模型进度"),
            NormalizedEvent(3.0, "TOOL_COMPLETED", "工具完成"),
        ]
        self.assertEqual(
            [_kind(item) for item in timeline_entries(session)],
            ["TOOL_COMPLETED"],
        )
        line = _timeline_line(
            NormalizedEvent(
                3.0,
                "TOOL_COMPLETED",
                "工具完成",
                metadata={"output": '{"message":"hidden output"}'},
            ),
        )
        self.assertNotIn("hidden output", render_plain(line))

    def test_activity_folds_completed_tool_boundaries(self) -> None:
        session = make_snapshot(1).sessions[0]
        session.events = [
            NormalizedEvent(
                1.0,
                "TOOL_RUNNING",
                "工具正在运行",
                source_id="start",
                metadata={
                    "call_id": "call-1",
                    "display_name": "Shell 命令",
                    "tool_name": "exec_command",
                    "command": "uv run tests",
                },
            ),
            NormalizedEvent(
                3.0,
                "TOOL_COMPLETED",
                "工具已返回",
                source_id="done",
                metadata={
                    "call_id": "call-1",
                    "display_name": "custom_tool_call_output",
                    "display_name_is_fallback": True,
                },
            ),
        ]

        operational = timeline_entries(session)

        self.assertEqual([_kind(item) for item in operational], ["TOOL_COMPLETED"])
        self.assertEqual(operational[0].metadata["duration_seconds"], 2.0)
        self.assertEqual(operational[0].metadata["display_name"], "Shell 命令")
        self.assertEqual(operational[0].metadata["tool_name"], "exec_command")
        rendered = render_plain(_timeline_line(operational[0]))
        self.assertIn("Shell 命令 调用完成", rendered)
        self.assertIn("工具", rendered)
        self.assertIn("exec_command", rendered)
        self.assertNotIn("custom_tool_call_output", rendered)
        self.assertIn("TOOL", render_plain(_timeline_line(operational[0], language="en")))

    def test_execution_trace_renders_command_and_pending_file(self) -> None:
        line = _timeline_line(
            NormalizedEvent(
                10.0,
                "TOOL_RUNNING",
                "工具正在运行",
                "exec",
                metadata={
                    "display_name": "exec",
                    "command": "uv run tests",
                    "cwd": "/workspace/project",
                    "files": ["/workspace/project/src/app.py"],
                },
            )
        )

        self.assertIn("写入", render_plain(line))
        self.assertIn("$ uv run tests", render_plain(line))
        self.assertIn("PENDING  /workspace/project/src/app.py", render_plain(line))
        en_rendered = render_plain(_timeline_line(
            NormalizedEvent(
                10.0,
                "TOOL_RUNNING",
                "工具正在运行",
                "exec",
                metadata={
                    "display_name": "exec",
                    "command": "uv run tests",
                    "cwd": "/workspace/project",
                    "files": ["/workspace/project/src/app.py"],
                },
            ),
            language="en",
        ))
        self.assertIn("WRITE", en_rendered)
        self.assertIn("FILE", en_rendered)
