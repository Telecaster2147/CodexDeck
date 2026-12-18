"""Turn completion, compaction and retention."""

from __future__ import annotations

import time
import unittest

from codexdeck.codex.events import normalize_rollout_record
from codexdeck.models import (
    AlertStatus,
    LifecycleState,
    NetworkEvidence,
    NetworkState,
    NormalizedEvent,
    RecoveryState,
)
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

    def test_later_turn_clears_current_failure_but_keeps_latest_failure(self) -> None:
        machine = SessionStateMachine(900)
        now = time.time()
        failed = normalize_rollout_record(
            {
                "timestamp": now - 3,
                "type": "event_msg",
                "payload": {
                    "type": "task_complete",
                    "turn_id": "turn-1",
                    "error": {"message": "first turn failed"},
                },
            },
            "failure",
        )[0]
        machine.ingest(
            "key",
            [
                event(now - 4, "TURN_STARTED", "start-1"),
                failed,
                NormalizedEvent(
                    now - 2,
                    "TURN_STARTED",
                    "TURN_STARTED",
                    source_id="start-2",
                    turn_id="turn-2",
                ),
                NormalizedEvent(
                    now - 1,
                    "TURN_COMPLETED",
                    "TURN_COMPLETED",
                    source_id="done-2",
                    turn_id="turn-2",
                ),
            ],
        )
        state = machine.derive("key", process(), NetworkEvidence(NetworkState.IDLE), now)
        self.assertEqual(state.lifecycle, LifecycleState.COMPLETED)
        self.assertIsNone(state.current_failure)
        self.assertEqual(state.latest_failure.message, "first turn failed")

    def test_model_progress_resolves_pre_request_alert_without_request_event(self) -> None:
        machine = SessionStateMachine(900)
        now = time.time()
        machine.ingest("key", [event(now - 80, "TURN_STARTED", "turn")])

        alerted = machine.derive("key", process(), NetworkEvidence(NetworkState.IDLE), now)
        self.assertEqual(alerted.alert, "PRE_REQUEST_STALL")

        machine.ingest("key", [event(now - 5, "MODEL_PROGRESS", "progress")])
        recovered = machine.derive("key", process(), NetworkEvidence(NetworkState.IDLE), now)

        self.assertEqual(recovered.lifecycle, LifecycleState.GENERATING)
        self.assertEqual(recovered.alert, "")
        self.assertEqual(recovered.alerts[-1].status, AlertStatus.RESOLVED)

    def test_non_phase_events_do_not_replace_the_latest_live_phase(self) -> None:
        machine = SessionStateMachine(900)
        now = time.time()
        machine.ingest(
            "key",
            [
                event(now - 10, "TURN_STARTED", "start"),
                event(now - 8, "MODEL_PROGRESS", "progress"),
                event(now - 6, "TOKEN_USAGE", "tokens"),
                event(now - 4, "KEEPALIVE", "keepalive"),
            ],
        )

        state = machine.derive("key", process(), NetworkEvidence(NetworkState.IDLE), now)

        self.assertEqual(state.lifecycle, LifecycleState.GENERATING)
        self.assertEqual(state.phase, "模型正在生成")
        self.assertEqual(state.phase_since, now - 8)
