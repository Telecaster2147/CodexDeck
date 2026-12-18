"""Timeline, diagnostics and user notices."""

from __future__ import annotations

import unittest

from codexdeck.models import NormalizedEvent, UnparsedPayload
from codexdeck.presentation.tui.textual_app import _timeline_line
from tests.test_tui import render_plain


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
