"""Socket sampling, stall recovery and process lifecycle."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from codexdeck.codex.processes import DiscoveryResult
from codexdeck.engine import MonitorEngine
from codexdeck.models import NetworkState, SocketInfo
from tests.test_engine import (
    FailingSockets,
    FakeDiscovery,
    FakeProc,
    FakeSockets,
    SuccessThenOverflowSockets,
    create_instance,
)


class LifecycleTests(unittest.TestCase):
    """Socket sampling, stall recovery and process lifecycle."""

    def test_network_stall_requires_two_windows(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            instance, process = create_instance(
                Path(temp) / "one", 51, "session", False, event_age_seconds=10
            )
            result = DiscoveryResult([process], {instance.instance_id: instance})

            def queued() -> SocketInfo:
                return SocketInfo(
                    "ESTAB",
                    0,
                    20,
                    "127.0.0.1:5000",
                    "203.0.113.1:443",
                    51,
                    route="external",
                )

            sockets = FakeSockets([{51: [queued()]}, {51: [queued()]}, {51: [queued()]}])
            engine = MonitorEngine(
                0.1,
                30,
                900,
                discovery=FakeDiscovery(result),
                sockets=sockets,
                proc=FakeProc(),
            )
            engine.baseline()
            first = engine.sample().sessions[0]
            second = engine.sample().sessions[0]
            self.assertEqual(first.network.state, NetworkState.SUSPECT)
            self.assertEqual(second.network.state, NetworkState.STALLED)

    def test_network_progress_records_recovery_after_suspect_window(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            instance, process = create_instance(
                Path(temp) / "one",
                52,
                "session-recovery",
                False,
                event_age_seconds=10,
            )
            result = DiscoveryResult([process], {instance.instance_id: instance})

            def socket(received: int) -> SocketInfo:
                return SocketInfo(
                    "ESTAB",
                    0,
                    20,
                    "127.0.0.1:5000",
                    "203.0.113.1:443",
                    52,
                    bytes_received=received,
                    route="external",
                )

            engine = MonitorEngine(
                0.1,
                30,
                900,
                discovery=FakeDiscovery(result),
                sockets=FakeSockets(
                    [
                        {52: [socket(0)]},
                        {52: [socket(0)]},
                        {52: [socket(10)]},
                    ]
                ),
                proc=FakeProc(),
            )
            engine.baseline()
            self.assertEqual(
                engine.sample().sessions[0].network.state,
                NetworkState.SUSPECT,
            )
            recovered = engine.sample().sessions[0]
            self.assertEqual(recovered.recovery.value, "RECOVERED")
            self.assertTrue(any(event.kind == "RECOVERED" for event in recovered.events))
            engine.close()

    def test_socket_timeout_reuses_snapshot_and_exposes_stale_age(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            instance, process = create_instance(
                Path(temp) / "one",
                55,
                "session-stale",
                False,
            )
            result = DiscoveryResult([process], {instance.instance_id: instance})
            engine = MonitorEngine(
                0.1,
                30,
                900,
                discovery=FakeDiscovery(result),
                sockets=FailingSockets(),
                proc=FakeProc(),
            )
            engine.baseline()
            snapshot = engine.sample()
            self.assertTrue(snapshot.sessions[0].network.stale)
            self.assertIsNotNone(snapshot.socket_data_stale_age_seconds)
            self.assertTrue(any("TCP 快照已过期" in item for item in snapshot.diagnostics))
            engine.close()

    def test_socket_overflow_retains_last_complete_set_and_publishes_stats(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            instance, process = create_instance(
                Path(temp) / "one",
                56,
                "session-socket-overflow",
                False,
            )
            result = DiscoveryResult([process], {instance.instance_id: instance})
            socket = SocketInfo(
                "ESTAB",
                0,
                0,
                "192.0.2.10:43122",
                "198.51.100.20:443",
                process.pid,
                route="external",
            )
            engine = MonitorEngine(
                0.1,
                30,
                900,
                discovery=FakeDiscovery(result),
                sockets=SuccessThenOverflowSockets({process.pid: [socket]}),
                proc=FakeProc(),
            )
            engine.baseline()
            snapshot = engine.sample()
            session = snapshot.sessions[0]
            self.assertTrue(session.network.stale)
            self.assertEqual(len(session.network.connections), 1)
            self.assertEqual(session.network.connections[0].state, "ESTAB")
            health = next(item for item in snapshot.collector_health if item.name == "socket")
            self.assertEqual(health.command.reason, "stdout_byte_budget")
            self.assertEqual(health.command.stdout_bytes_read, 16 * 1024 * 1024 + 1)
            engine.close()
