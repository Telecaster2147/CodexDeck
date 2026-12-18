"""Protocol event normalization and fallback handling."""

from __future__ import annotations

import unittest

from codexdeck.codex.events import (
    normalize_attention_record,
    normalize_collaboration_record,
    normalize_compaction_record,
    normalize_log,
    normalize_response_item,
    normalize_rollout_record,
    normalize_tool_record,
)
from codexdeck.codex.state_store import LogRecord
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

    def test_known_protocol_records_are_not_unparsed(self) -> None:
        for role in ("user", "system", "developer", None):
            with self.subTest(role=role):
                payload = {
                    "type": "message",
                    "content": [{"type": "input_text", "text": "protocol context"}],
                }
                if role is not None:
                    payload["role"] = role
                events = normalize_rollout_record(
                    {
                        "timestamp": "2026-07-16T00:00:00Z",
                        "type": "response_item",
                        "payload": payload,
                    },
                    f"message:{role}",
                )

                self.assertEqual(events, [])

        fixtures = {
            "web_search_call": ("web_search", "网页搜索"),
            "image_generation_call": ("image_generation", "生成图片"),
        }
        for item_type, (tool_name, display_name) in fixtures.items():
            with self.subTest(item_type=item_type):
                events = normalize_rollout_record(
                    {
                        "timestamp": 10.0,
                        "type": "response_item",
                        "payload": {
                            "type": item_type,
                            "status": "completed",
                            "action": {"query": "protocol fixture"},
                        },
                    },
                    item_type,
                )
                self.assertEqual([event.kind for event in events], ["TOOL_COMPLETED"])
                self.assertEqual(events[0].metadata["tool_name"], tool_name)
                self.assertEqual(events[0].metadata["display_name"], display_name)
                self.assertTrue(events[0].complete)

        for item_type in ("web_search_end", "image_generation_end"):
            with self.subTest(item_type=item_type):
                self.assertEqual(
                    normalize_rollout_record(
                        {
                            "timestamp": 10.0,
                            "type": "event_msg",
                            "payload": {"type": item_type, "call_id": "call-1"},
                        },
                        item_type,
                    ),
                    [],
                )

    def test_unparsed_record_retains_full_redacted_diagnostic_payload(self) -> None:
        events = normalize_rollout_record(
            {
                "timestamp": 10.0,
                "type": "event_msg",
                "payload": {
                    "type": "future_protocol_event",
                    "token": "secret-value",
                    "access_token": "access-value",
                    "client_secret": "client-value",
                    "nested": {"refresh-token": "refresh-value"},
                    "detail": "x" * 400,
                },
            },
            "future",
        )

        self.assertEqual([event.kind for event in events], ["UNPARSED_PAYLOAD"])
        payload = events[0].metadata["diagnostic_payload"]
        self.assertIn('"detail": "' + "x" * 300, payload)
        self.assertIn('"token": "[REDACTED]"', payload)
        self.assertNotIn("secret-value", payload)
        self.assertNotIn("access-value", payload)
        self.assertNotIn("client-value", payload)
        self.assertNotIn("refresh-value", payload)
        self.assertTrue(events[0].unparsed.truncated)
        self.assertEqual(
            events[0].metadata["diagnostic_redaction"],
            "best_effort_known_formats",
        )

    def test_unparsed_diagnostic_payload_has_a_hard_retention_limit(self) -> None:
        events = normalize_rollout_record(
            {
                "timestamp": 10.0,
                "type": "event_msg",
                "payload": {"type": "future_protocol_event", "detail": "x" * 10_000},
            },
            "future",
        )

        event = events[0]
        self.assertEqual(len(event.metadata["diagnostic_payload"]), 4 * 1024)
        self.assertGreater(event.metadata["diagnostic_payload_dropped_chars"], 0)

    def test_unparsed_records_distinguish_semantic_and_auxiliary_unknowns(self) -> None:
        phase = normalize_rollout_record(
            {
                "timestamp": 10.0,
                "type": "event_msg",
                "payload": {"type": "future_phase_transition", "status": "running"},
            },
            "phase",
        )[0]
        telemetry = normalize_rollout_record(
            {
                "timestamp": 11.0,
                "type": "event_msg",
                "payload": {"type": "future_usage_telemetry", "count": 3},
            },
            "telemetry",
        )[0]

        self.assertEqual(phase.metadata["semantic_scope"], "lifecycle")
        self.assertEqual(telemetry.metadata["semantic_scope"], "auxiliary")

    def test_nested_exec_and_patch_input_exposes_command_cwd_and_files(self) -> None:
        tool_input = (
            'const result = await tools.exec_command({"cmd":"rg -n refresh src",'
            '"workdir":"/workspace/project"});\n'
            'const patch = "*** Begin Patch\\n*** Update File: '
            '/workspace/project/src/app.py\\n*** End Patch";\n'
            "text(await tools.apply_patch(patch));"
        )
        events = normalize_rollout_record(
            {
                "timestamp": 10.0,
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "call_id": "call-1",
                    "name": "exec",
                    "input": tool_input,
                },
            },
            "tool",
        )
        events += normalize_rollout_record(
            {
                "timestamp": 20.0,
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call_output",
                    "call_id": "call-1",
                    "output": (
                        "Script running with cell ID 199\nWall time 10.0 seconds\nOutput:\n"
                    ),
                },
            },
            "tool-output",
        )

        metadata = events[0].metadata
        self.assertEqual(events[0].kind, "TOOL_RUNNING")
        self.assertEqual(metadata["command"], "rg -n refresh src")
        self.assertEqual(metadata["cwd"], "/workspace/project")
        self.assertEqual(metadata["files"], ["/workspace/project/src/app.py"])
        self.assertEqual(metadata["nested_tools"], ["exec_command", "apply_patch"])
        self.assertEqual(metadata["tool_name"], "exec_command + apply_patch")
        self.assertEqual(metadata["display_name"], "Shell 命令 + 应用补丁")
        self.assertEqual(metadata["category"], "shell")
        output = events[1].metadata
        self.assertEqual(output["output"], "")
        self.assertEqual(output["tool_name"], "")
        self.assertEqual(output["display_name"], "")
        self.assertTrue(output["display_name_is_fallback"])
        self.assertTrue(output["background_running"])
        self.assertEqual(output["background_cell_id"], "199")
        self.assertEqual(output["background_wait_seconds"], 10.0)
        self.assertTrue(output["background_output_empty"])

    def test_patch_apply_end_records_exact_file_operations(self) -> None:
        events = normalize_rollout_record(
            {
                "timestamp": 20.0,
                "type": "event_msg",
                "payload": {
                    "type": "patch_apply_end",
                    "turn_id": "turn-1",
                    "call_id": "call-1",
                    "success": True,
                    "status": "completed",
                    "changes": {
                        "/workspace/project/src/app.py": {
                            "type": "update",
                            "unified_diff": "@@ -1 +1 @@",
                        },
                        "/workspace/project/tests/test_app.py": {
                            "type": "add",
                            "unified_diff": "@@ -0,0 +1 @@",
                        },
                    },
                },
            },
            "patch",
        )

        self.assertEqual(events[0].kind, "FILE_CHANGE_APPLIED")
        self.assertEqual(len(events[0].metadata["files"]), 2)
        self.assertEqual(
            events[0].metadata["change_types"]["/workspace/project/src/app.py"],
            "update",
        )

    def test_tool_names_are_specific_for_plan_and_mcp_calls(self) -> None:
        plan = normalize_rollout_record(
            {
                "timestamp": 10.0,
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "call_id": "call-plan",
                    "name": "update_plan",
                    "input": '{"plan":[]}',
                },
            },
            "plan",
        )[0]
        mcp = normalize_rollout_record(
            {
                "timestamp": 11.0,
                "type": "event_msg",
                "payload": {
                    "type": "mcp_tool_call_begin",
                    "call_id": "call-mcp",
                    "server": "filesystem",
                    "tool": "read_file",
                },
            },
            "mcp",
        )[0]

        self.assertEqual(plan.metadata["tool_name"], "update_plan")
        self.assertEqual(plan.metadata["display_name"], "更新计划")
        self.assertEqual(plan.metadata["category"], "plan")
        self.assertEqual(mcp.metadata["tool_name"], "read_file")
        self.assertEqual(mcp.metadata["display_name"], "MCP filesystem/read_file")
        self.assertEqual(mcp.metadata["category"], "mcp")

    def test_real_compaction_log_shapes_mark_start_and_completion(self) -> None:
        start = normalize_log(
            LogRecord(
                1,
                100.0,
                "INFO",
                "codex_http_client::transport",
                "thread-1",
                "pid:42:session",
                "session_task.run:run_turn:run_auto_compact{reason=ContextLimit "
                "phase=MidTurn}: POST to https://example.test/responses",
            )
        )
        completed = normalize_log(
            LogRecord(
                2,
                180.0,
                "INFO",
                "codex_api::sse::responses",
                "thread-1",
                "pid:42:session",
                'SSE event: {"type":"response.completed","response":'
                '{"object":"response.compaction"}}',
            )
        )

        self.assertEqual(start[0].kind, "COMPACTING")
        self.assertEqual(completed[0].kind, "COMPACT_COMPLETED")

    def test_rollout_model_configuration_is_normalized_from_current_shapes(self) -> None:
        turn_context = normalize_rollout_record(
            {
                "timestamp": "2026-07-16T00:00:00Z",
                "type": "turn_context",
                "payload": {"model": "gpt-current", "reasoning_effort": "high"},
            },
            "context",
        )
        settings = normalize_rollout_record(
            {
                "timestamp": "2026-07-16T00:00:01Z",
                "type": "event_msg",
                "payload": {
                    "type": "thread_settings_applied",
                    "thread_settings": {
                        "model": "gpt-updated",
                        "reasoning_effort": "medium",
                    },
                },
            },
            "settings",
        )

        self.assertEqual(turn_context[0].kind, "MODEL_CONFIG")
        self.assertEqual(turn_context[0].metadata["model"], "gpt-current")
        self.assertEqual(settings[0].metadata["model"], "gpt-updated")
        self.assertEqual(settings[0].metadata["reasoning_effort"], "medium")

    def test_stream_error_is_reconnecting_not_failed(self) -> None:
        events = normalize_rollout_record(
            {
                "timestamp": "2026-07-15T00:00:00Z",
                "type": "event_msg",
                "payload": {
                    "type": "stream_error",
                    "message": "idle timeout",
                    "additional_details": "retry 2/5",
                    "codex_error_info": "response_stream_disconnected",
                    "turn_id": "turn-1",
                },
            },
            "line:1",
        )
        self.assertEqual(events[0].kind, "RECONNECTING")
        self.assertEqual(events[0].failure.message, "idle timeout")

    def test_turn_complete_error_is_terminal_failure_with_message(self) -> None:
        events = normalize_rollout_record(
            {
                "timestamp": "2026-07-15T00:00:00Z",
                "type": "event_msg",
                "payload": {
                    "type": "task_complete",
                    "turn_id": "turn-1",
                    "error": {
                        "message": "retry budget exhausted",
                        "codex_error_info": {
                            "response_too_many_failed_attempts": {"http_status_code": 502}
                        },
                    },
                },
            },
            "line:2",
        )
        self.assertEqual(events[0].kind, "TURN_FAILED")
        self.assertEqual(events[0].failure.category, "response_too_many_failed_attempts")
        self.assertIn("retry budget", events[0].failure.message)

    def test_terminal_failure_is_complete_and_redacts_credentials(self) -> None:
        long_detail = "diagnostic-" + "x" * 700
        events = normalize_rollout_record(
            {
                "timestamp": "2026-07-15T00:00:00Z",
                "type": "event_msg",
                "payload": {
                    "type": "task_complete",
                    "turn_id": "turn-secret",
                    "error": {
                        "message": "request failed token=secret-value",
                        "additional_details": long_detail,
                    },
                },
            },
            "line:secret",
        )
        failure = events[0].failure
        self.assertNotIn("secret-value", failure.message)
        self.assertIn("[REDACTED]", failure.message)
        self.assertEqual(failure.additional_details, long_detail)

    def test_non_turn_error_is_operation_error(self) -> None:
        events = normalize_rollout_record(
            {
                "timestamp": "2026-07-15T00:00:00Z",
                "type": "event_msg",
                "payload": {
                    "type": "error",
                    "message": "not steerable",
                    "codex_error_info": {"active_turn_not_steerable": {"turn_kind": "compact"}},
                },
            },
            "line:3",
        )
        self.assertEqual(events[0].kind, "OPERATION_ERROR")

    def test_sse_terminal_failure_has_error_message(self) -> None:
        from codexdeck.codex.events import normalize_log
        from codexdeck.codex.state_store import LogRecord

        body = (
            'SSE event: {"type":"response.failed","response":'
            '{"error":{"code":"server_error","message":"upstream failed"}}}'
        )
        events = normalize_log(
            LogRecord(1, 10.0, "ERROR", "codex_api::sse::responses", "s", "pid:1:x", body)
        )
        self.assertEqual(events[0].kind, "TURN_FAILED")
        self.assertEqual(events[0].failure.message, "upstream failed")
