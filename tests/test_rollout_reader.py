"""Incremental rollout reading and compatibility."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from codexdeck.codex.rollout import RolloutReader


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
