"""Timeline, diagnostics and user notices."""

from __future__ import annotations

import io
import unittest

from rich.console import Console

from codexdeck.models import DiagnosisFinding, NormalizedEvent, TokenUsageSummary, UnparsedPayload
from codexdeck.presentation.tui.diagnosis import (
    _diagnosis_details_renderable,
    _diagnosis_renderable,
)
from codexdeck.presentation.tui.textual_app import _timeline_line
from tests.test_tui import make_snapshot, render_plain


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
