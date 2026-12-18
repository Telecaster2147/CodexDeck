"""Background execution, command fragments and parallel batches."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from codexdeck.codex.rollout import RolloutReader
from codexdeck.codex.terminal import (
    TerminalProtocolParser,
    TerminalStore,
    TerminalUpdate,
    extract_terminal_updates,
)
from codexdeck.models import ChildProcessActivity, ProcessIdentity, TerminalCapability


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

    def test_parallel_mixed_tool_batch_preserves_each_terminal_identity(self) -> None:
        parser = TerminalProtocolParser()
        start = {
            "type": "response_item",
            "payload": {
                "type": "custom_tool_call",
                "call_id": "call-batch",
                "name": "exec",
                "input": """
const fixture = "tools.exec_command({cmd: 'not a real call'})";
// tools.exec_command({cmd: "also not real"});
const results = await Promise.all([
  tools.exec_command({cmd: "ruff check src", workdir: "/workspace-a"}),
  tools.view_image({path: "/workspace-a/screenshot.png"}),
  tools.exec_command({
    cmd: "python -m unittest discover -s tests -v",
    workdir: "/workspace-a"
  })
]);
""",
            },
        }
        output = {
            "type": "response_item",
            "payload": {
                "type": "custom_tool_call_output",
                "call_id": "call-batch",
                "output": [
                    {
                        "type": "input_text",
                        "text": "Script completed\nWall time 1.0 seconds\nOutput:\n",
                    },
                    {
                        "type": "input_text",
                        "text": json.dumps(
                            {
                                "wall_time_seconds": 0.2,
                                "exit_code": 0,
                                "output": "All checks passed!\n",
                            }
                        ),
                    },
                    {
                        "type": "input_text",
                        "text": json.dumps({"image_url": "data:image/png;base64,fixture"}),
                    },
                    {
                        "type": "input_text",
                        "text": json.dumps(
                            {
                                "wall_time_seconds": 1.0,
                                "session_id": 73002,
                                "output": "test_core ... ok\n",
                            }
                        ),
                    },
                ],
            },
        }

        initial = extract_terminal_updates(start, "start", 1.0, parser=parser)
        results = extract_terminal_updates(output, "output", 2.0, parser=parser)

        self.assertEqual(
            [(item.call_id, item.command) for item in initial],
            [
                ("call-batch:tool:0", "ruff check src"),
                (
                    "call-batch:tool:2",
                    "python -m unittest discover -s tests -v",
                ),
            ],
        )
        self.assertEqual([item.call_id for item in results], [item.call_id for item in initial])
        self.assertEqual(results[1].process_id, "73002")

        store = TerminalStore()
        store.apply("session", (*initial, *results))
        summaries = {item.command: item for item in store.summaries("session")}
        self.assertEqual(summaries["ruff check src"].status, "completed")
        test_command = "python -m unittest discover -s tests -v"
        self.assertEqual(summaries[test_command].process_id, "73002")
        self.assertEqual(summaries[test_command].status, "running")

        child = ChildProcessActivity(
            ProcessIdentity(42, 7),
            command=f"/bin/bash -c {test_command}",
            state="S",
        )
        store.reconcile_children("session", (child,), 3.0)
        self.assertEqual(
            [item.command for item in store.current_summaries("session")],
            [test_command],
        )
        store.reconcile_children("session", (), 4.0)
        store.reconcile_children("session", (), 5.0)
        self.assertEqual(store.current_summaries("session"), [])

    def test_rollout_reader_pairs_parallel_batch_across_incremental_reads(self) -> None:
        start = {
            "timestamp": "2026-07-17T00:00:00Z",
            "type": "response_item",
            "payload": {
                "type": "custom_tool_call",
                "call_id": "call-batch",
                "name": "exec",
                "input": (
                    "const values = await Promise.all(["
                    'tools.exec_command({cmd:"ruff check src"}),'
                    'tools.exec_command({cmd:"python -m unittest discover -s tests -v"})'
                    "]);"
                ),
            },
        }
        output = {
            "timestamp": "2026-07-17T00:00:01Z",
            "type": "response_item",
            "payload": {
                "type": "custom_tool_call_output",
                "call_id": "call-batch",
                "output": [
                    {"type": "input_text", "text": "Script completed\nOutput:\n"},
                    {
                        "type": "input_text",
                        "text": json.dumps(
                            {"wall_time_seconds": 0.1, "exit_code": 0, "output": "ok\n"}
                        ),
                    },
                    {
                        "type": "input_text",
                        "text": json.dumps(
                            {
                                "wall_time_seconds": 1.0,
                                "session_id": 73002,
                                "output": "test_core ... ok\n",
                            }
                        ),
                    },
                ],
            },
        }

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "rollout.jsonl"
            path.write_text(json.dumps(start) + "\n")
            reader = RolloutReader()
            initial = reader.read_with_activity(path)
            with path.open("a") as handle:
                handle.write(json.dumps(output) + "\n")
            completed = reader.read_with_activity(path)

        self.assertEqual(len(initial.terminal_updates), 2)
        self.assertEqual(len(completed.terminal_updates), 2)
        self.assertEqual(
            completed.terminal_updates[1].command,
            "python -m unittest discover -s tests -v",
        )
        self.assertEqual(completed.terminal_updates[1].process_id, "73002")

    def test_parser_scopes_identical_call_ids_to_their_rollout_stream(self) -> None:
        parser = TerminalProtocolParser()

        def invocation(command: str) -> dict[str, object]:
            return {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "call_id": "shared-call",
                    "name": "exec",
                    "input": f'await tools.exec_command({{"cmd":{json.dumps(command)}}});',
                },
            }

        def result(process_id: int) -> dict[str, object]:
            return {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call_output",
                    "call_id": "shared-call",
                    "output": [
                        {"type": "input_text", "text": "Script completed\nOutput:\n"},
                        {
                            "type": "input_text",
                            "text": json.dumps(
                                {
                                    "wall_time_seconds": 1.0,
                                    "session_id": process_id,
                                    "output": "ready\n",
                                }
                            ),
                        },
                    ],
                },
            }

        parser.parse(invocation("worker-a"), "a-start", 1.0, "rollout-a")
        parser.parse(invocation("worker-b"), "b-start", 1.0, "rollout-b")
        result_b = parser.parse(result(202), "b-output", 2.0, "rollout-b")
        result_a = parser.parse(result(101), "a-output", 2.0, "rollout-a")

        self.assertEqual((result_a[0].command, result_a[0].process_id), ("worker-a", "101"))
        self.assertEqual((result_b[0].command, result_b[0].process_id), ("worker-b", "202"))

    def test_parser_bounds_pending_batches_and_keeps_newest(self) -> None:
        parser = TerminalProtocolParser(max_pending_batches=2)
        for index in range(3):
            parser.parse(
                {
                    "type": "response_item",
                    "payload": {
                        "type": "custom_tool_call",
                        "call_id": f"call-{index}",
                        "name": "exec",
                        "input": f'await tools.exec_command({{"cmd":"worker-{index}"}});',
                    },
                },
                f"source-{index}",
                float(index),
                "rollout",
            )

        self.assertEqual(
            [call_id for _scope, call_id in parser.pending_batches],
            ["call-1", "call-2"],
        )
        self.assertEqual(parser.pending_batch_evictions, 1)
        self.assertEqual(parser.pending_batch_eviction_reason, "pending_batch_limit")

    def test_wrapper_output_fragments_keep_explicit_session_with_single_call(self) -> None:
        parser = TerminalProtocolParser()
        start = {
            "type": "response_item",
            "payload": {
                "type": "custom_tool_call",
                "call_id": "call-fragments",
                "name": "exec",
                "input": (
                    "const r = await tools.exec_command({"
                    'cmd:"python -m unittest discover -s tests -v"});'
                    "text(r.output);"
                    "if (r.session_id) text(`SESSION_ID=${r.session_id}`);"
                ),
            },
        }
        output = {
            "type": "response_item",
            "payload": {
                "type": "custom_tool_call_output",
                "call_id": "call-fragments",
                "output": [
                    {"type": "input_text", "text": "Script completed\nOutput:\n"},
                    {"type": "input_text", "text": "test_core ... ok\n"},
                    {"type": "input_text", "text": "SESSION_ID=73001"},
                ],
            },
        }

        parser.parse(start, "start", 1.0, "rollout")
        updates = parser.parse(output, "output", 2.0, "rollout")

        self.assertEqual(len(updates), 1)
        self.assertEqual(updates[0].process_id, "73001")
        self.assertEqual(updates[0].status, "running")
        self.assertEqual(updates[0].command, "python -m unittest discover -s tests -v")
        self.assertIn("test_core ... ok", updates[0].output)
        self.assertNotIn("SESSION_ID", updates[0].output)

    def test_stateless_wrapper_fragments_keep_outer_call_and_transcript(self) -> None:
        updates = extract_terminal_updates(
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call_output",
                    "call_id": "call-fragments",
                    "output": [
                        {"type": "input_text", "text": "Script completed\nOutput:\n"},
                        {"type": "input_text", "text": "test_core ... ok\n"},
                        {"type": "input_text", "text": "SESSION_ID=73001"},
                    ],
                },
            },
            "output",
            2.0,
        )

        self.assertEqual(len(updates), 1)
        self.assertEqual(updates[0].call_id, "call-fragments")
        self.assertEqual(updates[0].process_id, "73001")
        self.assertIn("test_core ... ok", updates[0].output)

    def test_plain_json_command_output_is_not_a_background_result(self) -> None:
        updates = extract_terminal_updates(
            {
                "type": "response_item",
                "payload": {
                    "type": "function_call_output",
                    "call_id": "call-json",
                    "output": (
                        "Script completed\nWall time 0.1 seconds\nOutput:\n"
                        '{"session_id": 42, "output": "application data"}'
                    ),
                },
            },
            "source",
            1.0,
        )

        self.assertEqual(updates[0].process_id, "")
        self.assertEqual(updates[0].status, "completed")

    def test_direct_command_completion_marks_final_transcript(self) -> None:
        store = TerminalStore()
        updates = (
            TerminalUpdate(
                "begin",
                1.0,
                call_id="call-1",
                command="printf done",
                status="running",
                terminal_candidate=True,
            ),
            TerminalUpdate(
                "end",
                2.0,
                call_id="call-1",
                command="printf done",
                status="completed",
                exit_code=0,
                output="done\n",
                capability=TerminalCapability.FINAL_TRANSCRIPT,
                terminal_candidate=True,
                cumulative=True,
            ),
        )

        store.apply("session", updates)
        terminal = store.summaries("session")[0]

        self.assertEqual(terminal.status, "completed")
        self.assertEqual(terminal.exit_code, 0)
        self.assertEqual(terminal.capability, TerminalCapability.FINAL_TRANSCRIPT)
        self.assertEqual(terminal.chunks[0].text, "done\n")

    def test_paginated_command_item_is_extracted_with_process_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "rollout.jsonl"
            path.write_text(
                json.dumps(
                    {
                        "timestamp": "2026-07-17T00:00:00Z",
                        "type": "event_msg",
                        "payload": {
                            "type": "item_completed",
                            "turn_id": "turn-1",
                            "item": {
                                "type": "command_execution",
                                "id": "item-1",
                                "process_id": "901",
                                "command": ["printf", "done"],
                                "cwd": "/workspace-a",
                                "source": "unified_exec_startup",
                                "status": "completed",
                                "stdout": "done\n",
                                "stderr": "warning\n",
                                "aggregated_output": "done\nwarning\n",
                                "exit_code": 0,
                                "duration": 1.25,
                            },
                        },
                    }
                )
                + "\n"
            )
            result = RolloutReader().read_with_activity(path)

        store = TerminalStore()
        store.apply("session", result.terminal_updates)
        terminal = store.summaries("session")[0]
        self.assertEqual(terminal.process_id, "901")
        self.assertEqual(terminal.command, "printf done")
        self.assertEqual(terminal.exit_code, 0)
        self.assertEqual(
            [(chunk.stream, chunk.text) for chunk in terminal.chunks],
            [("stdout", "done\n"), ("stderr", "warning\n")],
        )
        self.assertEqual([event.kind for event in result.events], ["TOOL_COMPLETED"])
        self.assertEqual(result.events[0].metadata["command"], "printf done")
        self.assertEqual(result.events[0].metadata["command_source"], "unified_exec_startup")
        self.assertEqual(result.events[0].metadata["duration_seconds"], 1.25)

    def test_current_unified_exec_running_shape_correlates_later_poll(self) -> None:
        store = TerminalStore()
        initial = extract_terminal_updates(
            {
                "type": "response_item",
                "payload": {
                    "type": "function_call_output",
                    "call_id": "call-start",
                    "output": (
                        "Process running with session ID 777\n"
                        "Wall time: 1 seconds\nOutput:\nready\n"
                    ),
                },
            },
            "initial",
            1.0,
        )
        poll_call = extract_terminal_updates(
            {
                "type": "response_item",
                "payload": {
                    "type": "function_call",
                    "call_id": "call-poll",
                    "name": "write_stdin",
                    "arguments": json.dumps({"session_id": 777, "chars": ""}),
                },
            },
            "poll-call",
            2.0,
        )
        poll_output = extract_terminal_updates(
            {
                "type": "response_item",
                "payload": {
                    "type": "function_call_output",
                    "call_id": "call-poll",
                    "output": "complete\n",
                },
            },
            "poll-output",
            3.0,
        )

        store.apply("session", initial + poll_call + poll_output)
        terminals = store.summaries("session")

        self.assertEqual(len(terminals), 1)
        self.assertEqual(terminals[0].process_id, "777")
        self.assertEqual(terminals[0].status, "running")
        self.assertEqual(terminals[0].capability, TerminalCapability.POLL_TRANSCRIPT)
        self.assertEqual(store.current_summaries("session"), [])
        self.assertEqual(
            "".join(chunk.text for chunk in terminals[0].chunks),
            "ready\ncomplete\n",
        )

    def test_serialized_background_process_id_stops_before_escape_delimiter(self) -> None:
        updates = extract_terminal_updates(
            {
                "type": "response_item",
                "payload": {
                    "type": "function_call_output",
                    "output": (
                        "Process running with session ID 321\\n"
                        "Wall time: 1 seconds\\nOutput:\\nready\\n"
                    ),
                },
            },
            "serialized",
            1.0,
        )

        self.assertEqual(updates[0].process_id, "321")
