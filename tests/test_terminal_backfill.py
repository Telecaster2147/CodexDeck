"""Terminal metadata recovery under bounded reads."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from codexdeck.codex.rollout import RolloutReader, TerminalMetadataBackfillCursor
from codexdeck.codex.terminal import TerminalStore, TerminalUpdate
from codexdeck.models import RolloutIdentity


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

    def test_metadata_backfill_skips_invalid_utf8_and_keeps_valid_record(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "rollout.jsonl"
            valid = json.dumps(
                {
                    "timestamp": "2026-07-17T00:00:01Z",
                    "type": "response_item",
                    "payload": {
                        "type": "function_call_output",
                        "call_id": "call-start",
                        "output": "Script running with cell ID 321\nWall time 1 seconds\nOutput:\n",
                    },
                }
            ).encode()
            path.write_bytes(b'{"output":"Script completed \xff"}\n' + valid + b"\n")
            stat = path.stat()
            state = TerminalMetadataBackfillCursor(
                inode=stat.st_ino,
                next_end=stat.st_size,
                floor=0,
                process_ids={"321"},
                process_call_ids={"321": set()},
            )

            updates, _finished = RolloutReader()._terminal_metadata_backfill_step(
                path,
                state,
                512 * 1024,
            )

        self.assertEqual(len(updates), 1)
        self.assertEqual(updates[0].process_id, "321")

    def test_metadata_backfill_private_identity_state_is_bounded_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "rollout.jsonl"
            path.write_text("{}\n")
            stat = path.stat()
            reader = RolloutReader()
            reader.bootstrap_truncated.add(str(path))
            updates = tuple(
                TerminalUpdate(
                    f"source-{index}",
                    float(index),
                    process_id=f"PROCESS_{index}",
                    terminal_candidate=True,
                    scope=RolloutIdentity(path, stat.st_dev, stat.st_ino, 0),
                )
                for index in range(6)
            )

            with patch("codexdeck.codex.rollout_backfill.MAX_TERMINAL_METADATA_PROCESS_IDS", 2):
                reader._advance_terminal_metadata_backfill(
                    path,
                    stat.st_size,
                    updates,
                    inode=stat.st_ino,
                    generation=0,
                    allow=False,
                    max_bytes=0,
                )
                state = reader.terminal_metadata_backfills[str(path)]
                first_dropped = reader.terminal_metadata_dropped[str(path)]
                reader._advance_terminal_metadata_backfill(
                    path,
                    stat.st_size,
                    (
                        TerminalUpdate(
                            "later-source",
                            10.0,
                            process_id="LATER_PROCESS",
                            terminal_candidate=True,
                            scope=RolloutIdentity(path, stat.st_dev, stat.st_ino, 0),
                        ),
                    ),
                    inode=stat.st_ino,
                    generation=0,
                    allow=False,
                    max_bytes=0,
                )

            self.assertEqual(len(state.process_ids), 2)
            self.assertIn(str(path), reader.terminal_metadata_saturated)
            self.assertGreaterEqual(first_dropped, 4)
            self.assertGreater(reader.terminal_metadata_dropped[str(path)], first_dropped)

    def test_later_unknown_process_can_start_backfill_after_bootstrap(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "rollout.jsonl"
            initial = [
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
                            "Script running with cell ID 321\nWall time 1 seconds\nOutput:\nready\n"
                        ),
                    },
                },
            ]
            initial.extend(
                {
                    "timestamp": "2026-07-17T00:00:02Z",
                    "type": "event_msg",
                    "payload": {"type": "token_count", "padding": "x" * 120},
                }
                for _ in range(20)
            )
            path.write_text("".join(json.dumps(record) + "\n" for record in initial))

            with patch("codexdeck.codex.rollout.MAX_SESSION_TAIL", 700):
                reader = RolloutReader()
                first = reader.read_with_activity(path)
                self.assertEqual(first.terminal_updates, ())

                later = [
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
                            "output": "request complete\n",
                        },
                    },
                ]
                with path.open("a") as handle:
                    handle.write("".join(json.dumps(record) + "\n" for record in later))
                result = reader.read_with_activity(path)

        store = TerminalStore()
        store.apply("session", result.terminal_updates)
        terminal = store.summaries("session")[0]
        self.assertEqual(terminal.process_id, "321")
        self.assertEqual(terminal.command, "python worker.py")
        self.assertEqual(terminal.cwd, "/workspace-a")
