"""Background execution, command fragments and parallel batches."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from codexdeck.codex.rollout import RolloutReader
from codexdeck.codex.terminal import TerminalStore, extract_terminal_updates
from codexdeck.models import TerminalCapability


class TerminalProtocolTests(unittest.TestCase):
    """Background execution, command fragments and parallel batches."""

    def test_background_exec_and_polls_form_one_transcript(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "rollout.jsonl"
            records = [
                {
                    "timestamp": "2026-07-17T00:00:00Z",
                    "type": "response_item",
                    "payload": {
                        "type": "function_call",
                        "call_id": "call-start",
                        "name": "exec_command",
                        "arguments": json.dumps({"cmd": "make watch", "workdir": "/workspace-a"}),
                    },
                },
                {
                    "timestamp": "2026-07-17T00:00:01Z",
                    "type": "response_item",
                    "payload": {
                        "type": "function_call_output",
                        "call_id": "call-start",
                        "output": (
                            "Script running with cell ID 321\n"
                            "Wall time 1 seconds\nOutput:\nserver ready\n"
                        ),
                    },
                },
                {
                    "timestamp": "2026-07-17T00:00:02Z",
                    "type": "response_item",
                    "payload": {
                        "type": "function_call",
                        "call_id": "call-poll",
                        "name": "write_stdin",
                        "arguments": json.dumps({"session_id": 321, "chars": ""}),
                    },
                },
                {
                    "timestamp": "2026-07-17T00:00:03Z",
                    "type": "response_item",
                    "payload": {
                        "type": "function_call_output",
                        "call_id": "call-poll",
                        "output": "request complete\n",
                    },
                },
            ]
            path.write_text("".join(json.dumps(record) + "\n" for record in records))
            result = RolloutReader().read_with_activity(path)

        store = TerminalStore()
        self.assertTrue(store.apply("instance:session", result.terminal_updates))
        terminals = store.summaries("instance:session")

        self.assertEqual(len(terminals), 1)
        terminal = terminals[0]
        self.assertEqual(terminal.process_id, "321")
        self.assertEqual(terminal.command, "make watch")
        self.assertEqual(terminal.cwd, "/workspace-a")
        self.assertEqual(terminal.status, "running")
        self.assertEqual(terminal.capability, TerminalCapability.POLL_TRANSCRIPT)
        self.assertEqual(
            "".join(chunk.text for chunk in terminal.chunks),
            "server ready\nrequest complete\n",
        )

    def test_array_content_parts_preserve_background_output_and_nested_tool_identity(self) -> None:
        records = [
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "call_id": "call-start",
                    "name": "exec",
                    "input": (
                        "const result = await tools.exec_command("
                        '{"cmd":"npm run dev","workdir":"/workspace-a"});'
                    ),
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call_output",
                    "call_id": "call-start",
                    "output": [
                        {
                            "type": "output_text",
                            "text": "Script completed\nWall time 1.0 seconds\nOutput:\n",
                        },
                        {
                            "type": "output_text",
                            "text": (
                                "Process running with session ID 777\n"
                                "Wall time: 1 seconds\nOutput:\nready\n"
                            ),
                        },
                    ],
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "call_id": "call-poll",
                    "name": "exec",
                    "input": (
                        'const result = await tools.write_stdin({"session_id":777,"chars":""});'
                    ),
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call_output",
                    "call_id": "call-poll",
                    "output": [
                        {
                            "type": "output_text",
                            "text": "Script completed\nWall time 0.1 seconds\nOutput:\n",
                        },
                        {"type": "output_text", "text": "request complete\n"},
                    ],
                },
            },
        ]
        updates = tuple(
            update
            for index, record in enumerate(records)
            for update in extract_terminal_updates(record, f"source-{index}", float(index))
        )
        store = TerminalStore()

        store.apply("session", updates)
        terminal = store.summaries("session")[0]

        self.assertEqual(terminal.process_id, "777")
        self.assertEqual(terminal.command, "npm run dev")
        self.assertEqual(terminal.cwd, "/workspace-a")
        self.assertEqual(terminal.status, "running")
        self.assertEqual(
            "".join(chunk.text for chunk in terminal.chunks),
            "ready\nrequest complete\n",
        )

    def test_completed_command_output_does_not_parse_embedded_process_fixture(self) -> None:
        records = [
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "call_id": "call-source",
                    "name": "exec",
                    "input": (
                        "const result = await tools.exec_command("
                        '{"cmd":"sed -n 1,80p tests/test_terminal.py"});'
                    ),
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call_output",
                    "call_id": "call-source",
                    "output": (
                        "Script completed\nWall time 0.1 seconds\nOutput:\n"
                        'fixture = "Process running with session ID 321\\n'
                        'Wall time: 1 second\\nOutput:\\nready"\n'
                    ),
                },
            },
        ]
        updates = tuple(
            update
            for index, record in enumerate(records)
            for update in extract_terminal_updates(record, f"source-{index}", float(index))
        )
        store = TerminalStore()

        store.apply("session", updates)

        terminal = store.summaries("session")[0]
        self.assertEqual(terminal.process_id, "")
        self.assertEqual(terminal.status, "completed")
        self.assertEqual(store.current_summaries("session"), [])

    def test_unified_exec_json_result_exposes_background_session_id(self) -> None:
        updates = extract_terminal_updates(
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call_output",
                    "call_id": "call-background",
                    "output": [
                        {
                            "type": "input_text",
                            "text": "Script completed\nWall time 1.2 seconds\nOutput:\n",
                        },
                        {
                            "type": "input_text",
                            "text": json.dumps(
                                {
                                    "wall_time_seconds": 1.0,
                                    "session_id": 79038,
                                    "output": "ready\n",
                                }
                            ),
                        },
                    ],
                },
            },
            "source",
            1.0,
        )

        self.assertEqual(updates[0].process_id, "79038")
        self.assertEqual(updates[0].status, "running")
        self.assertEqual(updates[0].output, "ready\n")
