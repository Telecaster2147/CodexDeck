"""Full collector windows with intermittent socket failures."""

from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock

from codexdeck.app import exit_code
from codexdeck.codex.processes import DiscoveryResult
from codexdeck.engine import MonitorEngine
from codexdeck.models import MonitorSnapshot, NetworkState, ProcessTreeActivity, SocketInfo
from codexdeck.presentation.attention import attention_queue
from codexdeck.presentation.doctor import doctor_dict
from codexdeck.utils import CommandError
from tests.test_engine import FakeDiscovery, FakeProc, FixedProcessActivity, create_instance


class StaleTcpTests(unittest.TestCase):
    def engine(self, *received: int | None) -> MonitorEngine:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        instance, process = create_instance(Path(temp.name) / "one", 51, "session", False, 10)
        discovery = FakeDiscovery(DiscoveryResult([process], {instance.instance_id: instance}))
        sockets = Mock()
        sockets.last_command_result = None
        sockets.snapshot.side_effect = [
            CommandError("ss timed out") if count is None else {
                51: [SocketInfo(
                    "ESTAB", 0, 20, "192.0.2.1:5000", "203.0.113.1:443", 51,
                    bytes_received=count, route="external",
                )]
            }
            for count in (0, *received)
        ]
        engine = MonitorEngine(
            2, 30, 900, discovery=discovery, sockets=sockets, proc=FakeProc(),
            process_activity=FixedProcessActivity(ProcessTreeActivity(available=True)),
        )
        self.addCleanup(engine.close)
        engine.baseline()
        return engine

    def assert_stale(self, snapshot: MonitorSnapshot) -> None:
        session = snapshot.sessions[0]
        self.assertEqual(session.network.state, NetworkState.UNKNOWN)
        self.assertTrue(session.network.stale)
        self.assertIsNotNone(session.network.stale_age_seconds)
        self.assertEqual(session.network.connections[0].send_q, 20)
        self.assertFalse(session.completeness.network.complete)
        self.assertFalse(any(event.kind == "RECOVERED" for event in session.events))
        self.assertEqual(snapshot.summary()["network_stalls"], 0)
        self.assertNotIn("network_stall", [a.category for a in attention_queue(snapshot.sessions)])
        self.assertEqual(exit_code(snapshot), 0)
        self.assertEqual(exit_code(snapshot, strict_observation=True), 5)
        report = doctor_dict(snapshot)
        self.assertEqual(report["observer_status"], "degraded")
        self.assertEqual(report["workload_status"], "healthy")

    def test_timeouts_after_baseline_cannot_confirm_stall(self) -> None:
        engine = self.engine(None, None)
        self.assert_stale(engine.sample())
        self.assert_stale(engine.sample())

    def test_suspect_windows_cannot_span_timeout(self) -> None:
        engine = self.engine(0, None, 0, 0)
        self.assertEqual(engine.sample().sessions[0].network.state, NetworkState.SUSPECT)
        self.assert_stale(engine.sample())
        self.assertEqual(engine.sample().sessions[0].network.state, NetworkState.SUSPECT)
        confirmed = engine.sample()
        self.assertEqual(confirmed.sessions[0].network.state, NetworkState.STALLED)
        self.assertTrue(confirmed.sessions[0].completeness.network.complete)
        self.assertEqual(exit_code(confirmed), 2)
        self.assertEqual(exit_code(confirmed, strict_observation=True), 2)
        self.assertIn("network_stall", [a.category for a in attention_queue(confirmed.sessions)])
        self.assertEqual(doctor_dict(confirmed)["workload_status"], "incident")

    def test_confirmed_stall_then_outage_requires_fresh_progress_for_recovery(self) -> None:
        engine = self.engine(0, 0, None, None, 10, 20)
        engine.sample()
        confirmed = engine.sample()
        for _ in range(2):
            stale = engine.sample()
            self.assert_stale(stale)
            self.assertIn("此前已确认", stale.sessions[0].network.reason)
        for _ in range(2):
            active = engine.sample().sessions[0]
            self.assertEqual(active.network.state, NetworkState.ACTIVE)
            self.assertEqual(active.recovery.value, "RECOVERED")
            self.assertEqual(sum(event.kind == "RECOVERED" for event in active.events), 1)
        self.assertEqual(confirmed.sessions[0].network.state, NetworkState.STALLED)
        self.assertFalse(confirmed.sessions[0].network.stale)
        self.assert_stale(stale)

    def test_separate_tcp_incidents_each_record_one_recovery(self) -> None:
        engine = self.engine(0, None, 10, 10, None, 20)
        for count in (1, 2):
            engine.sample()
            engine.sample()
            active = engine.sample().sessions[0]
            self.assertEqual(sum(event.kind == "RECOVERED" for event in active.events), count)

    def test_cached_sockets_do_not_follow_reused_pid(self) -> None:
        engine = self.engine(0, None, 10)
        engine.sample()
        processes = engine.discovery.result.processes
        processes[0] = replace(processes[0], identity=replace(processes[0].identity, start_time=999))
        stale = engine.sample().sessions[0]
        self.assertFalse(stale.network.connections)
        self.assertEqual(engine.sample().sessions[0].network.state, NetworkState.SUSPECT)

    def test_fast_refresh_progress_counts_in_next_full_window(self) -> None:
        engine = self.engine(0, 0)
        first = engine.sample()
        with Path(first.sessions[0].process.rollout_path).open("a") as output:
            output.write(json.dumps({
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "type": "response_item",
                "payload": {"type": "custom_tool_call", "call_id": "call", "name": "write_file"},
            }) + "\n")
        fast = engine.refresh_events(first)
        self.assertEqual(fast.sessions[0].network.state, NetworkState.SUSPECT)
        self.assertEqual(engine.sample().sessions[0].network.state, NetworkState.IDLE)
