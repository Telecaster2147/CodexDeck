"""Turn completion, compaction and retention."""

from __future__ import annotations

import time
import unittest

from codexdeck.codex.events import normalize_rollout_record
from codexdeck.models import LifecycleState, NetworkEvidence, NetworkState, RecoveryState
from codexdeck.state_machine import SessionStateMachine
from tests.test_core import event, process


class TurnTransitionTests(unittest.TestCase):
    """Turn completion, compaction and retention."""

    def test_terminal_failure_is_deduplicated_by_turn(self) -> None:
        machine = SessionStateMachine(900)
        now = time.time()
        first = normalize_rollout_record(
            {
                "timestamp": now,
                "type": "event_msg",
                "payload": {"type": "error", "turn_id": "t", "message": "short"},
            },
            "1",
        )[0]
        second = normalize_rollout_record(
            {
                "timestamp": now + 1,
                "type": "event_msg",
                "payload": {
                    "type": "task_complete",
                    "turn_id": "t",
                    "error": {
                        "message": "long message",
                        "additional_details": "full details",
                    },
                },
            },
            "2",
        )[0]
        machine.ingest("key", [first, second])
        failures = [item for item in machine.events["key"] if item.kind == "TURN_FAILED"]
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0].failure.additional_details, "full details")

    def test_terminal_failure_does_not_remain_reconnecting(self) -> None:
        machine = SessionStateMachine(900)
        now = time.time()
        failed = normalize_rollout_record(
            {
                "timestamp": now,
                "type": "event_msg",
                "payload": {
                    "type": "task_complete",
                    "turn_id": "turn-1",
                    "error": {"message": "failed"},
                },
            },
            "3",
        )[0]
        machine.ingest(
            "key",
            [event(now - 2, "TURN_STARTED", "1"), event(now - 1, "RECONNECTING", "2"), failed],
        )
        state = machine.derive("key", process(), NetworkEvidence(NetworkState.IDLE), now + 1)
        self.assertEqual(state.lifecycle, LifecycleState.FAILED)
        self.assertEqual(state.recovery, RecoveryState.NONE)
