"""Incremental rollout reading and compatibility."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from codexdeck.codex.ingress import (
    MAX_INGRESS_BYTES_PER_TICK,
    MAX_INGRESS_RECORDS_PER_TICK,
    MAX_JSONL_RECORD_BYTES,
)
from codexdeck.codex.rollout import (
    MAX_PROTOCOL_FAMILY_COUNTERS,
    OTHER_PROTOCOL_FAMILY,
    BoundedFamilyCounter,
    RolloutReader,
)


class RolloutTests(unittest.TestCase):

    def test_idle_read_reuses_validated_anchor(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "rollout.jsonl"
            path.write_bytes(b"{}\n" * 100)
            reader = RolloutReader()
            first = reader.read_with_activity(path)
            original = Path.open
            with patch.object(Path, "open", autospec=True, side_effect=original) as opened:
                second = reader.read_with_activity(path)
            self.assertEqual(opened.call_count, 1)
            self.assertFalse(second.activity.changed)
            self.assertEqual(first.activity.anchor_hash, second.activity.anchor_hash)

    def test_supplied_budget_makes_progress_even_at_zero(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "rollout.jsonl"
            path.write_bytes(b"{}\n" * 3)
            reader = RolloutReader()
            result = reader.read_with_activity(path, parse_budget_seconds=0)
            self.assertEqual(result.activity.record_count, 1)
            self.assertEqual(result.activity.backlog_bytes, 6)
            result = reader.read_with_activity(path, parse_budget_seconds=0)
            self.assertEqual(result.activity.record_count, 1)
            self.assertEqual(result.activity.backlog_bytes, 3)

    def test_bootstrap_at_record_boundary_keeps_the_first_complete_record(self):
        import tempfile
        from unittest.mock import patch

        first = b'{"type":"event_msg","payload":{"type":"task_started","turn_id":"one"}}\n'
        second = b'{"type":"event_msg","payload":{"type":"task_started","turn_id":"two"}}\n'
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "rollout.jsonl"
            path.write_bytes(first + second)
            with patch("codexdeck.codex.rollout.MAX_SESSION_TAIL", len(second)):
                reader = RolloutReader()
                result = reader.read_with_activity(path)
            self.assertEqual(result.activity.gap_count, 0)
            self.assertEqual(result.activity.complete_record_count, 1)
            self.assertFalse(reader.cursors[str(path)].skipping_oversize)

    def test_rollout_same_inode_rewrite_uses_new_generation_and_anchor(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "rollout.jsonl"

            def record(kind: str) -> str:
                return (
                    json.dumps(
                        {
                            "timestamp": 10,
                            "type": "event_msg",
                            "payload": {"type": kind, "turn_id": "TURN_ID"},
                        }
                    )
                    + "\n"
                )

            path.write_text(record("task_started"))
            reader = RolloutReader()
            first = reader.read_with_activity(path)
            path.write_text(record("task_complete"))
            second = reader.read_with_activity(path)

            self.assertEqual([event.kind for event in second.events], ["TURN_COMPLETED"])
            self.assertEqual(second.activity.generation, 1)
            self.assertTrue(second.activity.stream_uncertain)
            self.assertTrue(second.activity.anchor_hash)
            self.assertNotEqual(first.events[0].source_id, second.events[0].source_id)
            self.assertEqual(second.events[0].metadata["stream_generation"], 1)
            self.assertEqual(second.events[0].metadata["stream_offset"], 0)

    def test_burst_is_consumed_in_bounded_ordered_quanta(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "rollout.jsonl"
            records = [
                {
                    "timestamp": float(index + 1),
                    "type": "event_msg",
                    "payload": {"type": "token_count", "info": {"context_tokens": index}},
                }
                for index in range(MAX_INGRESS_RECORDS_PER_TICK + 40)
            ]
            path.write_text("".join(json.dumps(record) + "\n" for record in records))
            reader = RolloutReader()
            timestamps: list[float] = []
            activities = []

            while True:
                result = reader.read_with_activity(path)
                activities.append(result.activity)
                timestamps.extend(event.source_timestamp for event in result.events)
                if not result.activity.backlog_bytes:
                    break

            self.assertTrue(activities[0].budget_exceeded)
            self.assertGreater(activities[0].backlog_bytes, 0)
            self.assertTrue(
                all(item.bytes_read <= MAX_INGRESS_BYTES_PER_TICK for item in activities)
            )
            self.assertTrue(
                all(item.record_count <= MAX_INGRESS_RECORDS_PER_TICK for item in activities)
            )
            self.assertEqual(timestamps, sorted(timestamps))
            self.assertEqual(len(timestamps), len(records))
            self.assertEqual(activities[-1].backlog_bytes, 0)

    def test_oversize_unterminated_record_enters_bounded_skip_and_recovers(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "rollout.jsonl"
            path.write_bytes(b"x" * (MAX_JSONL_RECORD_BYTES + 1))
            reader = RolloutReader()

            oversized = reader.read_with_activity(path)
            self.assertEqual(len(reader.cursors[str(path)].partial), 0)
            self.assertEqual(oversized.activity.oversize_record_count, 1)
            self.assertEqual(oversized.activity.gap_count, 1)
            self.assertGreater(oversized.activity.skipped_bytes, MAX_JSONL_RECORD_BYTES)
            self.assertTrue(oversized.activity.gap_hash)

            with path.open("ab") as handle:
                handle.write(
                    b"\n"
                    + json.dumps(
                        {
                            "timestamp": 10.0,
                            "type": "event_msg",
                            "payload": {"type": "task_started", "turn_id": "turn"},
                        }
                    ).encode()
                    + b"\n"
                )
            recovered = reader.read_with_activity(path)

            self.assertEqual([item.kind for item in recovered.events], ["TURN_STARTED"])
            self.assertEqual(recovered.activity.backlog_bytes, 0)
            self.assertFalse(reader.cursors[str(path)].skipping_oversize)

    def test_hot_rollout_quantum_does_not_block_another_path(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            hot = root / "hot.jsonl"
            ready = root / "ready.jsonl"
            hot.write_bytes(b"x" * (MAX_INGRESS_BYTES_PER_TICK * 2))
            ready.write_text(
                json.dumps(
                    {
                        "timestamp": 20.0,
                        "type": "event_msg",
                        "payload": {"type": "task_started", "turn_id": "ready"},
                    }
                )
                + "\n"
            )
            reader = RolloutReader()

            hot_result = reader.read_with_activity(hot)
            ready_result = reader.read_with_activity(ready)

            self.assertLessEqual(hot_result.activity.bytes_read, MAX_INGRESS_BYTES_PER_TICK)
            self.assertGreater(hot_result.activity.backlog_bytes, 0)
            self.assertEqual([item.kind for item in ready_result.events], ["TURN_STARTED"])

    def test_parse_wall_budget_rewinds_before_unconsumed_record(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "rollout.jsonl"
            path.write_text(
                "".join(
                    json.dumps(
                        {
                            "timestamp": index + 1,
                            "type": "event_msg",
                            "payload": {"type": "task_started", "turn_id": str(index)},
                        }
                    )
                    + "\n"
                    for index in range(3)
                )
            )
            reader = RolloutReader()

            with patch(
                "codexdeck.codex.rollout.time.monotonic",
                side_effect=[0.0, 0.0, 1.0, 1.0],
            ):
                limited = reader.read_with_activity(path)

            self.assertEqual(limited.activity.record_count, 1)
            self.assertTrue(limited.activity.budget_exceeded)
            self.assertGreater(limited.activity.backlog_records_lower_bound, 0)
            remainder = reader.read_with_activity(path)
            self.assertEqual([item.source_timestamp for item in remainder.events], [2.0, 3.0])

    def test_backlog_age_persists_until_source_is_caught_up(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "rollout.jsonl"
            path.write_bytes(b"x" * (MAX_INGRESS_BYTES_PER_TICK * 3))
            reader = RolloutReader()

            with patch("codexdeck.codex.rollout.time.time", return_value=100.0):
                first = reader.read_with_activity(path)
            with patch("codexdeck.codex.rollout.time.time", return_value=110.0):
                second = reader.read_with_activity(path)

            self.assertEqual(first.activity.backlog_age_seconds, 0.0)
            self.assertEqual(second.activity.backlog_age_seconds, 10.0)
            self.assertGreater(second.activity.backlog_bytes, 0)

    def test_manual_compact_empty_task_is_detected_across_incremental_reads(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "rollout.jsonl"
            records = [
                {
                    "timestamp": "2026-07-17T00:00:00Z",
                    "type": "event_msg",
                    "payload": {
                        "type": "token_count",
                        "info": {
                            "last_token_usage": {"input_tokens": 216_402},
                            "model_context_window": 353_400,
                        },
                    },
                },
                {
                    "timestamp": "2026-07-17T00:00:01Z",
                    "type": "event_msg",
                    "payload": {"type": "turn_aborted", "turn_id": "old"},
                },
            ]
            path.write_text("".join(json.dumps(record) + "\n" for record in records))
            reader = RolloutReader()
            reader.read(path)

            with path.open("a") as handle:
                handle.write(
                    json.dumps(
                        {
                            "timestamp": "2026-07-17T00:00:02Z",
                            "type": "event_msg",
                            "payload": {"type": "task_started", "turn_id": "compact-turn"},
                        }
                    )
                    + "\n"
                )
            started = reader.read(path)

            self.assertEqual(
                [event.kind for event in started],
                ["TURN_STARTED"],
            )

            with path.open("a") as handle:
                handle.write(
                    json.dumps(
                        {
                            "timestamp": "2026-07-17T00:01:02Z",
                            "type": "compacted",
                            "payload": {"window_number": 2},
                        }
                    )
                    + "\n"
                )
            completed = reader.read(path)
            self.assertEqual(
                [event.kind for event in completed],
                ["COMPACTING", "COMPACT_COMPLETED"],
            )
            compacting, compacted = completed
            self.assertEqual(compacting.timestamp, 1784246402.0)
            self.assertEqual(compacting.metadata["trigger"], "manual")
            self.assertAlmostEqual(compacting.metadata["context_ratio"], 216_402 / 353_400)
            self.assertEqual(compacted.metadata["trigger"], "manual")

    def test_user_message_prevents_empty_task_compact_inference(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "rollout.jsonl"
            records = [
                {
                    "timestamp": "2026-07-17T00:00:00Z",
                    "type": "event_msg",
                    "payload": {
                        "type": "token_count",
                        "info": {
                            "last_token_usage": {"input_tokens": 216_402},
                            "model_context_window": 353_400,
                        },
                    },
                },
                {
                    "timestamp": "2026-07-17T00:00:01Z",
                    "type": "event_msg",
                    "payload": {"type": "turn_complete", "turn_id": "old"},
                },
                {
                    "timestamp": "2026-07-17T00:00:02Z",
                    "type": "event_msg",
                    "payload": {"type": "user_message", "message": "继续工作"},
                },
                {
                    "timestamp": "2026-07-17T00:00:03Z",
                    "type": "event_msg",
                    "payload": {"type": "task_started", "turn_id": "normal-turn"},
                },
            ]
            path.write_text("".join(json.dumps(record) + "\n" for record in records))

            events = RolloutReader().read(path)

            self.assertEqual(
                [event.kind for event in events],
                ["TOKEN_USAGE", "TURN_COMPLETED", "TURN_STARTED"],
            )

    def test_normal_task_started_before_turn_context_is_not_compact(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "rollout.jsonl"
            records = [
                {
                    "timestamp": "2026-07-17T00:00:00Z",
                    "type": "event_msg",
                    "payload": {"type": "turn_complete", "turn_id": "old"},
                },
                {
                    "timestamp": "2026-07-17T00:00:01Z",
                    "type": "event_msg",
                    "payload": {"type": "task_started", "turn_id": "normal-turn"},
                },
                {
                    "timestamp": "2026-07-17T00:00:01.010Z",
                    "type": "turn_context",
                    "payload": {"turn_id": "normal-turn", "model": "gpt-test"},
                },
                {
                    "timestamp": "2026-07-17T00:00:01.020Z",
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "user",
                        "content": [{"type": "input_text", "text": "continue"}],
                    },
                },
            ]
            path.write_text("".join(json.dumps(record) + "\n" for record in records))

            events = RolloutReader().read(path)

            self.assertEqual(
                [event.kind for event in events],
                ["TURN_COMPLETED", "TURN_STARTED", "MODEL_CONFIG"],
            )
            self.assertFalse(any(event.kind.startswith("COMPACT") for event in events))

    def test_compacted_and_legacy_companion_emit_one_completion(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "rollout.jsonl"
            records = [
                {
                    "timestamp": "2026-07-17T00:00:00Z",
                    "type": "event_msg",
                    "payload": {"type": "task_started", "turn_id": "normal-turn"},
                },
                {
                    "timestamp": "2026-07-17T00:00:00.010Z",
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "user",
                        "content": [{"type": "input_text", "text": "continue"}],
                    },
                },
                {
                    "timestamp": "2026-07-17T00:00:01Z",
                    "type": "compacted",
                    "payload": {"message": "summary"},
                },
                {
                    "timestamp": "2026-07-17T00:00:01.010Z",
                    "type": "event_msg",
                    "payload": {"type": "context_compacted"},
                },
            ]
            path.write_text("".join(json.dumps(record) + "\n" for record in records))
            reader = RolloutReader()

            events = reader.read(path)

            completions = [event for event in events if event.kind == "COMPACT_COMPLETED"]
            self.assertEqual(len(completions), 1)
            self.assertEqual(completions[0].metadata["trigger"], "auto")
            self.assertEqual(reader.unknown_counts({str(path)}), {})

    def test_partial_jsonl_record_is_completed_once(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "rollout.jsonl"
            meta = {
                "timestamp": "2026-07-15T00:00:00Z",
                "type": "session_meta",
                "payload": {"id": "s"},
            }
            partial = (
                '{"timestamp":"2026-07-15T00:00:01Z","type":"event_msg",'
                '"payload":{"type":"task_started"'
            )
            path.write_text(json.dumps(meta) + "\n" + partial)
            reader = RolloutReader()
            self.assertEqual(reader.read(path), [])
            with path.open("a") as handle:
                handle.write(',"turn_id":"t1"}}\n')
            events = reader.read(path)
            self.assertEqual([event.kind for event in events], ["TURN_STARTED"])
            self.assertEqual(reader.read(path), [])

    def test_invalid_utf8_record_is_ignored_without_losing_later_events(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "rollout.jsonl"
            valid = json.dumps(
                {
                    "timestamp": "2026-07-15T00:00:01Z",
                    "type": "event_msg",
                    "payload": {"type": "task_started", "turn_id": "t1"},
                }
            ).encode()
            path.write_bytes(b'{"invalid":"\xe6"}\n' + valid + b"\n")

            result = RolloutReader().read_with_activity(path)

            self.assertEqual([event.kind for event in result.events], ["TURN_STARTED"])
            self.assertEqual(result.activity.ignored_record_count, 1)

    def test_unknown_types_are_counted_but_known_non_health_events_are_not(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "rollout.jsonl"
            records = [
                {
                    "timestamp": "2026-07-15T00:00:00Z",
                    "type": "event_msg",
                    "payload": {"type": "user_message"},
                },
                {
                    "timestamp": "2026-07-15T00:00:00Z",
                    "type": "response_item",
                    "payload": {"type": "message", "role": "system", "content": []},
                },
                {
                    "timestamp": "2026-07-15T00:00:00Z",
                    "type": "response_item",
                    "payload": {"type": "message", "role": "developer", "content": []},
                },
                {
                    "timestamp": "2026-07-15T00:00:01Z",
                    "type": "event_msg",
                    "payload": {"type": "future_protocol_event"},
                },
            ]
            path.write_text("".join(json.dumps(record) + "\n" for record in records))
            reader = RolloutReader()
            events = reader.read(path)
            self.assertEqual([event.kind for event in events], ["UNPARSED_PAYLOAD"])
            self.assertEqual(events[0].unparsed.source_type, "event_msg:future_protocol_event")
            self.assertEqual(len(events[0].unparsed.sha256), 64)
            self.assertIsNotNone(events[0].observed_at)
            self.assertEqual(events[0].source_timestamp, events[0].timestamp)
            self.assertEqual(
                reader.unknown_counts({str(path)}),
                {"event_msg:future_protocol_event": 1},
            )

    def test_protocol_family_counters_bound_cardinality_without_losing_total(self) -> None:
        counter = BoundedFamilyCounter(max_families=4)
        for _ in range(20):
            counter.add("dominant")
        for index in range(20):
            counter.add(f"family-{index}")

        snapshot = counter.snapshot()
        self.assertLessEqual(len(counter.counts), 4)
        self.assertEqual(sum(snapshot.values()), 40)
        self.assertGreater(snapshot[OTHER_PROTOCOL_FAMILY], 0)
        self.assertIn("dominant", snapshot)
        self.assertGreater(counter.dropped_family_count, 0)

    def test_rollout_tracks_observed_codex_cli_versions(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "rollout.jsonl"
            path.write_text(
                '{"timestamp":"2026-07-26T00:00:00Z","type":"session_meta",'
                '"payload":{"id":"SESSION_ID","cli_version":"0.145.0"}}\n'
            )
            reader = RolloutReader()
            reader.read(path)

            self.assertEqual(reader.version_counts({str(path)}), {"0.145.0": 1})

    def test_rollout_unknown_family_overflow_remains_visible_as_other(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "rollout.jsonl"
            records = [
                {
                    "timestamp": "2026-07-15T00:00:00Z",
                    "type": "event_msg",
                    "payload": {"type": f"future_family_{index}"},
                }
                for index in range(MAX_PROTOCOL_FAMILY_COUNTERS + 12)
            ]
            path.write_text("".join(json.dumps(record) + "\n" for record in records))
            reader = RolloutReader()
            for _ in range(8):
                result = reader.read_with_activity(path)
                if not result.activity.backlog_bytes:
                    break
            self.assertEqual(result.activity.backlog_bytes, 0)

            unknown = reader.unknown_counts({str(path)})
            summary = reader.family_counter_summary({str(path)})
            self.assertLessEqual(len(unknown), MAX_PROTOCOL_FAMILY_COUNTERS + 1)
            self.assertEqual(sum(unknown.values()), len(records))
            self.assertGreater(unknown[OTHER_PROTOCOL_FAMILY], 0)
            self.assertEqual(summary["unknown_total"], len(records))
            self.assertGreater(summary["unknown_dropped_family_count"], 0)

    def test_truncation_resets_cursor_and_unknown_counts(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "rollout.jsonl"
            unknown = {
                "timestamp": "2026-07-15T00:00:00Z",
                "type": "event_msg",
                "payload": {"type": "future_protocol_event"},
            }
            path.write_text(json.dumps(unknown) + "\n")
            reader = RolloutReader()
            reader.read(path)
            completed = {
                "timestamp": "2026-07-15T00:00:01Z",
                "type": "event_msg",
                "payload": {"type": "task_complete", "turn_id": "turn"},
            }
            path.write_text(json.dumps(completed) + "\n")
            events = reader.read(path)
            self.assertEqual([event.kind for event in events], ["TURN_COMPLETED"])
            self.assertEqual(reader.unknown_counts({str(path)}), {})

    def test_bounded_bootstrap_marks_earlier_context_unavailable(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "rollout.jsonl"
            records = [
                {
                    "timestamp": "2026-07-15T00:00:00Z",
                    "type": "event_msg",
                    "payload": {"type": "user_message", "message": "x" * 80},
                },
                {
                    "timestamp": "2026-07-15T00:00:01Z",
                    "type": "event_msg",
                    "payload": {"type": "task_complete", "turn_id": "turn"},
                },
            ]
            path.write_text("".join(json.dumps(record) + "\n" for record in records))
            reader = RolloutReader()
            with patch("codexdeck.codex.rollout.MAX_SESSION_TAIL", 100):
                reader.read(path)
            self.assertTrue(reader.has_truncated_context({str(path)}))
