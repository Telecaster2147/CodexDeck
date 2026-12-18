"""Turn completion, compaction and retention."""

from __future__ import annotations

import time
import unittest
from dataclasses import replace

from codexdeck.codex.events import normalize_rollout_record
from codexdeck.models import (
    AlertStatus,
    LifecycleState,
    NetworkEvidence,
    NetworkState,
    NormalizedEvent,
    RecoveryState,
)
from codexdeck.state_machine import BoundedDedupeFilter, SessionStateMachine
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

    def test_progress_after_terminal_recovers_when_turn_start_is_not_loaded(self) -> None:
        machine = SessionStateMachine(900)
        now = time.time()
        machine.ingest(
            "key",
            [
                event(now - 20, "TURN_COMPLETED", "old-terminal"),
                replace(event(now - 8, "REQUEST_SENT", "request"), turn_id=""),
                replace(event(now - 3, "RESPONSE_STARTED", "response"), turn_id=""),
            ],
        )

        state = machine.derive("key", process(), NetworkEvidence(NetworkState.IDLE), now)

        self.assertEqual(state.lifecycle, LifecycleState.GENERATING)
        self.assertEqual(state.phase, "上游已接收请求")
        self.assertEqual(state.phase_since, now - 3)

    def test_new_progress_clears_completion_while_previous_start_is_retained(self) -> None:
        machine = SessionStateMachine(900)
        network = NetworkEvidence(NetworkState.IDLE)
        machine.ingest(
            "key",
            [
                event(10, "TURN_STARTED", "previous-start"),
                event(12, "TURN_COMPLETED", "previous-completion"),
                event(13, "TOOL_COMPLETED", "late-same-turn-result"),
            ],
        )
        completed = machine.derive("key", process(), network, 14)
        self.assertEqual(completed.lifecycle, LifecycleState.COMPLETED)

        machine.ingest(
            "key",
            [replace(event(15, "TOOL_RUNNING", "next-tool"), turn_id="turn-2")],
        )
        running = machine.derive("key", process(), network, 16)
        self.assertEqual(running.lifecycle, LifecycleState.RUNNING_TOOL)
        self.assertEqual(running.phase_since, 15)

    def test_compacting_remains_visible_during_its_model_stream(self) -> None:
        machine = SessionStateMachine(900)
        now = time.time()
        machine.ingest(
            "key",
            [
                event(now - 20, "TURN_STARTED", "start"),
                event(now - 18, "COMPACTING", "compact-start"),
                event(now - 16, "RESPONSE_STARTED", "compact-response"),
                event(now - 8, "MODEL_PROGRESS", "compact-progress"),
            ],
        )

        compacting = machine.derive("key", process(), NetworkEvidence(NetworkState.ACTIVE), now)

        self.assertEqual(compacting.lifecycle, LifecycleState.COMPACTING)
        self.assertEqual(compacting.phase, "正在压缩上下文")
        self.assertEqual(compacting.phase_since, now - 18)

        machine.ingest(
            "key",
            [
                event(now - 4, "COMPACT_COMPLETED", "compact-done"),
                event(now - 2, "MODEL_PROGRESS", "normal-progress"),
            ],
        )
        resumed = machine.derive("key", process(), NetworkEvidence(NetworkState.ACTIVE), now)

        self.assertEqual(resumed.lifecycle, LifecycleState.GENERATING)
        self.assertEqual(resumed.phase, "模型正在生成")

    def test_duplicate_compaction_sources_count_as_one_transition(self) -> None:
        machine = SessionStateMachine(900)
        now = time.time()
        machine.ingest(
            "key",
            [
                event(now - 20, "TURN_STARTED", "start"),
                event(now - 18, "COMPACTING", "compact-log"),
                event(now - 17.8, "COMPACTING", "compact-log-duplicate"),
                event(now - 2, "COMPACT_COMPLETED", "compact-sse"),
                event(now - 1.9, "COMPACT_COMPLETED", "compact-rollout"),
            ],
        )

        retained = machine.retained_events("key")

        self.assertEqual(sum(item.kind == "COMPACTING" for item in retained), 1)
        self.assertEqual(sum(item.kind == "COMPACT_COMPLETED" for item in retained), 1)

    def test_compaction_summary_survives_event_retention_trim(self) -> None:
        machine = SessionStateMachine(10_000)
        now = time.time()
        compact_start = NormalizedEvent(
            now - 900,
            "COMPACTING",
            "正在压缩上下文",
            source_id="compact-start",
            turn_id="compact-turn",
            metadata={
                "trigger": "manual",
                "context_tokens": 216_402,
                "context_window": 353_400,
            },
        )
        compact_done = NormalizedEvent(
            now - 840,
            "COMPACT_COMPLETED",
            "上下文压缩完成",
            source_id="compact-done",
            turn_id="compact-turn",
            metadata={"trigger": "manual"},
        )
        noise = [
            event(now - 800 + index, "MODEL_PROGRESS", f"noise-{index}") for index in range(501)
        ]

        machine.ingest("key", [compact_start, compact_done, *noise])
        state = machine.derive("key", process(), NetworkEvidence(NetworkState.IDLE), now)

        self.assertFalse(
            any(item.kind.startswith("COMPACT") for item in machine.retained_events("key"))
        )
        self.assertEqual(len(state.compactions), 1)
        self.assertEqual(state.compactions[0].trigger, "manual")
        self.assertEqual(state.compactions[0].started_at, now - 900)
        self.assertEqual(state.compactions[0].completed_at, now - 840)
        self.assertEqual(state.compactions[0].context_tokens, 216_402)

    def test_event_retention_is_exactly_500(self) -> None:
        machine = SessionStateMachine(900)
        machine.ingest(
            "key",
            [event(float(index), "MODEL_PROGRESS", str(index)) for index in range(550)],
        )
        self.assertEqual(len(machine.events["key"]), 500)
        self.assertEqual(machine.events["key"][0].source_id, "50")

    def test_bounded_dedupe_filter_never_forgets_inserted_identity(self) -> None:
        dedupe = BoundedDedupeFilter(bit_count=64)
        dedupe.add("old-source")
        for index in range(10_000):
            dedupe.add(f"source-{index}")

        self.assertIn("old-source", dedupe)
        self.assertLessEqual(len(dedupe), 64)
        self.assertTrue(dedupe.degraded)

    def test_state_private_dedupe_and_clock_domains_stay_bounded_under_churn(self) -> None:
        machine = SessionStateMachine(900, dedupe_filter_bits=64)
        machine.ingest(
            "key",
            [
                NormalizedEvent(
                    float(index + 1),
                    "MODEL_PROGRESS",
                    "progress",
                    source=f"arbitrary-source-{index}",
                    source_id=f"source-{index}",
                    observed_at=float(index + 1),
                )
                for index in range(2_000)
            ],
        )
        machine.ingest(
            "key",
            [
                NormalizedEvent(
                    1.0,
                    "MODEL_PROGRESS",
                    "replayed",
                    source="arbitrary-source-0",
                    source_id="source-0",
                    observed_at=3_000.0,
                )
            ],
        )

        state = machine.derive("key", process(), NetworkEvidence(NetworkState.IDLE), now=3_000.0)
        self.assertLessEqual(len(machine.seen["key"]), 64)
        self.assertEqual(set(machine.clock_state["key"]), {"external_wall_clock"})
        self.assertLessEqual(
            sum(event.source_id == "source-0" for event in machine.events["key"]), 1
        )
        self.assertTrue(state.event_telemetry.dedupe_filter_degraded)
        self.assertGreater(state.event_telemetry.dedupe_filter_matches, 0)
        self.assertTrue(
            any(finding.conclusion == "事件去重记忆接近饱和" for finding in state.diagnosis)
        )

    def test_stale_mutable_stream_generation_cannot_reopen_completed_compact(self) -> None:
        machine = SessionStateMachine(900)
        path_hash = "a" * 64

        def stream_event(
            generation: int,
            kind: str,
            timestamp: float,
            source_id: str,
        ) -> NormalizedEvent:
            return NormalizedEvent(
                timestamp,
                kind,
                kind,
                source="rollout",
                source_id=source_id,
                observed_at=timestamp + 0.1,
                metadata={
                    "stream_path_sha256": path_hash,
                    "stream_generation": generation,
                },
            )

        machine.ingest(
            "key",
            [
                stream_event(1, "COMPACTING", 10.0, "generation-1-start"),
                stream_event(1, "COMPACT_COMPLETED", 11.0, "generation-1-complete"),
            ],
        )
        machine.ingest(
            "key",
            [stream_event(0, "COMPACTING", 12.0, "delayed-generation-0")],
        )
        machine.ingest(
            "key",
            [stream_event(2, "COMPACTING", 11.0, "generation-2-same-time")],
        )

        state = machine.derive("key", process(), NetworkEvidence(NetworkState.IDLE), now=13.0)
        self.assertNotIn("delayed-generation-0", {item.source_id for item in machine.events["key"]})
        self.assertIn("generation-2-same-time", {item.source_id for item in machine.events["key"]})
        self.assertEqual(state.compactions[-1].status, "completed")
        self.assertEqual(state.event_telemetry.stale_stream_generation_dropped, 1)
        self.assertEqual(state.event_telemetry.stream_generation_advances, 1)
        self.assertTrue(
            any(finding.conclusion == "可变证据流 generation 已降级" for finding in state.diagnosis)
        )

    def test_mutable_stream_identity_guard_has_fixed_cardinality(self) -> None:
        machine = SessionStateMachine(900)
        events = [
            NormalizedEvent(
                float(index + 1),
                "MODEL_PROGRESS",
                "progress",
                source="rollout",
                source_id=f"stream-{index}",
                observed_at=float(index + 1),
                metadata={
                    "stream_path_sha256": f"{index:064x}",
                    "stream_generation": 0,
                },
            )
            for index in range(40)
        ]
        machine.ingest("key", events)

        state = machine.derive("key", process(), NetworkEvidence(NetworkState.IDLE), now=50.0)
        self.assertEqual(len(machine.stream_generations["key"]), 32)
        self.assertEqual(state.event_telemetry.stream_identity_limit_dropped, 8)

    def test_event_telemetry_reports_observation_latency_and_unknown_rate(self) -> None:
        machine = SessionStateMachine(900)
        machine.ingest(
            "key",
            [
                NormalizedEvent(
                    10.0,
                    "MODEL_PROGRESS",
                    "progress",
                    source_id="known",
                    observed_at=10.1,
                ),
                NormalizedEvent(
                    11.0,
                    "UNPARSED_PAYLOAD",
                    "unknown",
                    source_id="unknown",
                    observed_at=11.3,
                ),
            ],
        )

        state = machine.derive("key", process(), NetworkEvidence(NetworkState.IDLE), now=12.0)

        self.assertEqual(state.event_telemetry.total_events, 2)
        self.assertEqual(state.event_telemetry.unparsed_events, 1)
        self.assertEqual(state.event_telemetry.unknown_rate, 0.5)
        self.assertAlmostEqual(state.event_telemetry.observation_p50_seconds, 0.2)
