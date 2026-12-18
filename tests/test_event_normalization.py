"""Protocol event normalization and fallback handling."""

from __future__ import annotations

import unittest

from codexdeck.codex.events import (
    normalize_attention_record,
    normalize_collaboration_record,
    normalize_compaction_record,
    normalize_response_item,
    normalize_rollout_record,
    normalize_tool_record,
)
from codexdeck.models import AttentionState


class EventNormalizationTests(unittest.TestCase):

    def test_rollout_handlers_own_their_record_families(self) -> None:
        cases = (
            (
                "attention",
                normalize_attention_record(1.0, "request_user_input", {}, "source", "turn"),
                "ACTION_REQUIRED",
            ),
            (
                "tool",
                normalize_tool_record(
                    1.0,
                    "exec_command_begin",
                    {"type": "exec_command_begin", "command": "true"},
                    "source",
                    "turn",
                ),
                "TOOL_RUNNING",
            ),
            (
                "collaboration",
                normalize_collaboration_record(
                    1.0,
                    "collab_agent_spawn_end",
                    {"type": "collab_agent_spawn_end", "thread_id": "child"},
                    "source",
                    "turn",
                ),
                "AGENT_SPAWNED",
            ),
            (
                "response",
                normalize_response_item(
                    1.0,
                    "agent_message",
                    {"type": "agent_message", "message": "progress"},
                    "source",
                    "turn",
                ),
                "MODEL_PROGRESS",
            ),
            (
                "compaction",
                normalize_compaction_record(
                    1.0,
                    "event_msg",
                    "item_started",
                    {"type": "item_started", "item": {"type": "compaction"}},
                    "source",
                    "turn",
                ),
                "COMPACTING",
            ),
        )

        for name, events, expected_kind in cases:
            with self.subTest(name=name):
                self.assertIsNotNone(events)
                self.assertEqual(events[0].kind, expected_kind)  # type: ignore[index]

    def test_action_required_protocol_events_are_typed(self) -> None:
        fixtures = {
            "exec_approval_request": AttentionState.APPROVAL,
            "apply_patch_approval_request": AttentionState.APPROVAL,
            "request_permissions": AttentionState.PERMISSIONS,
            "request_user_input": AttentionState.USER_INPUT,
            "elicitation_request": AttentionState.MCP_ELICITATION,
            "auth_elicitation_request": AttentionState.AUTH_ELICITATION,
        }
        for item_type, expected in fixtures.items():
            with self.subTest(item_type=item_type):
                events = normalize_rollout_record(
                    {
                        "timestamp": 10.0,
                        "type": "event_msg",
                        "payload": {
                            "type": item_type,
                            "turn_id": "turn-1",
                            "call_id": "call-1",
                            "reason": "需要确认",
                        },
                    },
                    item_type,
                )
                self.assertEqual(events[0].kind, "ACTION_REQUIRED")
                self.assertEqual(events[0].metadata["attention_state"], expected.value)

    def test_url_elicitation_is_classified_as_auth(self) -> None:
        events = normalize_rollout_record(
            {
                "timestamp": 10.0,
                "type": "event_msg",
                "payload": {
                    "type": "elicitation_request",
                    "request": {"mode": "url", "message": "Sign in"},
                },
            },
            "auth-url",
        )

        self.assertEqual(events[0].metadata["attention_state"], "AUTH_ELICITATION")

    def test_attention_response_protocol_events_are_typed(self) -> None:
        for item_type in (
            "exec_approval",
            "patch_approval",
            "resolve_elicitation",
            "user_input_answer",
            "request_permissions_response",
        ):
            with self.subTest(item_type=item_type):
                events = normalize_rollout_record(
                    {
                        "timestamp": 11.0,
                        "type": "event_msg",
                        "payload": {"type": item_type, "call_id": "call-1"},
                    },
                    item_type,
                )
                self.assertEqual([event.kind for event in events], ["ACTION_RESOLVED"])

    def test_explicit_compact_user_message_requests_compaction(self) -> None:
        events = normalize_rollout_record(
            {
                "timestamp": "2026-07-17T00:00:00Z",
                "type": "event_msg",
                "payload": {"type": "user_message", "message": "/compact"},
            },
            "compact-command",
        )

        self.assertEqual([event.kind for event in events], ["COMPACT_REQUESTED"])
        self.assertEqual(events[0].metadata["trigger"], "manual")

    def test_context_compacted_can_backfill_manual_start(self) -> None:
        events = normalize_rollout_record(
            {
                "timestamp": "2026-07-17T00:01:00Z",
                "type": "event_msg",
                "payload": {"type": "context_compacted"},
            },
            "compact-completed",
            inferred_manual_compact=True,
            context_tokens=216_402,
            context_window=353_400,
            compact_started_at=1784246402.0,
            compact_started_source_id="compact-started",
            compact_started_turn_id="compact-turn",
        )

        self.assertEqual(
            [event.kind for event in events],
            ["COMPACTING", "COMPACT_COMPLETED"],
        )
        self.assertEqual(events[0].timestamp, 1784246402.0)
        self.assertEqual(events[1].metadata["trigger"], "manual")

    def test_reasoning_summary_preserves_official_summary_text(self) -> None:
        events = normalize_rollout_record(
            {
                "timestamp": "2026-07-16T00:00:00Z",
                "type": "response_item",
                "payload": {
                    "type": "reasoning",
                    "summary": [{"type": "summary_text", "text": "检查刷新路径"}],
                    "encrypted_content": "ciphertext",
                },
            },
            "reasoning",
        )

        self.assertEqual(events[0].kind, "REASONING_SUMMARY")
        self.assertEqual(events[0].detail, "检查刷新路径")
        self.assertTrue(events[0].metadata["summary_available"])
        self.assertTrue(events[0].metadata["encrypted"])
