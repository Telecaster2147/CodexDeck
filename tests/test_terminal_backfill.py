"""Terminal metadata recovery under bounded reads."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from codexdeck.codex.rollout import RolloutReader
from codexdeck.codex.terminal import TerminalStore


class BackfillTests(unittest.TestCase):
    """Terminal metadata recovery under bounded reads."""

    def test_cold_start_backfills_terminal_metadata_without_old_output(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "rollout.jsonl"
            records = [
                {
                    "timestamp": "2026-07-16T23:59:58Z",
                    "type": "response_item",
                    "payload": {
                        "type": "function_call",
                        "call_id": "unrelated-start",
                        "name": "exec_command",
                        "arguments": json.dumps({"cmd": "old watch"}),
                    },
                },
                {
                    "timestamp": "2026-07-16T23:59:59Z",
                    "type": "response_item",
                    "payload": {
                        "type": "function_call_output",
                        "call_id": "unrelated-start",
                        "output": (
                            "Script running with cell ID 999\n"
                            "Wall time 1 seconds\nOutput:\nunrelated output\n"
                        ),
                    },
                },
                {
                    "timestamp": "2026-07-17T00:00:00Z",
                    "type": "response_item",
                    "payload": {
                        "type": "custom_tool_call",
                        "call_id": "call-start",
                        "name": "exec",
                        "input": (
                            'await tools.exec_command({cmd:"npm run dev", workdir:"/workspace-a"});'
                        ),
                    },
                },
                {
                    "timestamp": "2026-07-17T00:00:01Z",
                    "type": "response_item",
                    "payload": {
                        "type": "custom_tool_call_output",
                        "call_id": "call-start",
                        "output": (
                            "Script running with cell ID 321\n"
                            "Wall time 1 seconds\nOutput:\nold output\n"
                        ),
                    },
                },
            ]
            records.extend(
                {
                    "timestamp": "2026-07-17T00:00:02Z",
                    "type": "event_msg",
                    "payload": {"type": "token_count", "padding": "x" * 120},
                }
                for _ in range(12)
            )
            records.extend(
                [
                    {
                        "timestamp": "2026-07-17T00:00:03Z",
                        "type": "response_item",
                        "payload": {
                            "type": "custom_tool_call",
                            "call_id": "call-poll",
                            "name": "exec",
                            "input": 'await tools.write_stdin({session_id:321, chars:""});',
                        },
                    },
                    {
                        "timestamp": "2026-07-17T00:00:04Z",
                        "type": "response_item",
                        "payload": {
                            "type": "custom_tool_call_output",
                            "call_id": "call-poll",
                            "output": "recent output\n",
                        },
                    },
                ]
            )
            path.write_text("".join(json.dumps(record) + "\n" for record in records))

            with (
                patch("codexdeck.codex.rollout.MAX_SESSION_TAIL", 700),
                patch("codexdeck.codex.rollout_backfill.MAX_TERMINAL_METADATA_BACKFILL", 16 * 1024),
            ):
                reader = RolloutReader()
                result = reader.read_with_activity(path)

        store = TerminalStore()
        store.apply("session", result.terminal_updates)
        terminals = store.summaries("session")
        self.assertEqual(len(terminals), 1)
        terminal = terminals[0]
        self.assertTrue(reader.has_truncated_context({str(path)}))
        self.assertEqual(terminal.process_id, "321")
        self.assertEqual(terminal.command, "npm run dev")
        self.assertEqual(terminal.cwd, "/workspace-a")
        self.assertEqual("".join(chunk.text for chunk in terminal.chunks), "recent output\n")

    def test_metadata_backfill_is_chunked_and_disabled_on_fast_refresh(self) -> None:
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
                        "arguments": json.dumps(
                            {"cmd": "python worker.py", "workdir": "/workspace-a"}
                        ),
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
                            "Wall time 1 seconds\nOutput:\nold output\n"
                        ),
                    },
                },
            ]
            records.extend(
                {
                    "timestamp": "2026-07-17T00:00:02Z",
                    "type": "event_msg",
                    "payload": {"type": "token_count", "padding": "x" * 100},
                }
                for _ in range(30)
            )
            records.extend(
                [
                    {
                        "timestamp": "2026-07-17T00:00:03Z",
                        "type": "response_item",
                        "payload": {
                            "type": "function_call",
                            "call_id": "call-poll",
                            "name": "write_stdin",
                            "arguments": json.dumps({"session_id": 321, "chars": ""}),
                        },
                    },
                    {
                        "timestamp": "2026-07-17T00:00:04Z",
                        "type": "response_item",
                        "payload": {
                            "type": "function_call_output",
                            "call_id": "call-poll",
                            "output": "recent output\n",
                        },
                    },
                ]
            )
            path.write_text("".join(json.dumps(record) + "\n" for record in records))

            with (
                patch("codexdeck.codex.rollout.MAX_SESSION_TAIL", 700),
                patch("codexdeck.codex.rollout_backfill.MAX_TERMINAL_METADATA_BACKFILL", 8 * 1024),
                patch("codexdeck.codex.rollout_backfill.MAX_TERMINAL_METADATA_BACKFILL_CHUNK", 256),
                patch("codexdeck.codex.rollout_backfill.TERMINAL_METADATA_LINE_OVERLAP", 512),
            ):
                reader = RolloutReader()
                store = TerminalStore()
                first = reader.read_with_activity(path)
                store.apply("session", first.terminal_updates)
                self.assertEqual(store.summaries("session")[0].command, "")
                pending = reader.terminal_metadata_backfills[str(path)]
                after_first_chunk = pending.next_end

                fast = reader.read_with_activity(
                    path,
                    allow_terminal_metadata_backfill=False,
                )
                store.apply("session", fast.terminal_updates)
                self.assertEqual(pending.next_end, after_first_chunk)
                self.assertEqual(fast.terminal_updates, ())

                for _ in range(30):
                    result = reader.read_with_activity(path)
                    store.apply("session", result.terminal_updates)
                    if store.summaries("session")[0].command:
                        break

        terminal = store.summaries("session")[0]
        self.assertEqual(terminal.command, "python worker.py")
        self.assertEqual(terminal.cwd, "/workspace-a")
        self.assertEqual("".join(chunk.text for chunk in terminal.chunks), "recent output\n")
