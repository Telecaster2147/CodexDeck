"""Socket sampling, stall recovery and process lifecycle."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

from codexdeck.app import exit_code
from codexdeck.codex.processes import DiscoveryResult
from codexdeck.engine import MonitorEngine
from codexdeck.models import (
    ChildProcessActivity,
    NetworkState,
    ProcessIdentity,
    ProcessInfo,
    ProcessTreeActivity,
    SocketInfo,
)
from tests.test_engine import (
    FailingSockets,
    FakeDiscovery,
    FakeProc,
    FakeSockets,
    FixedProcessActivity,
    SequencedDiscovery,
    SuccessThenOverflowSockets,
    SwitchingRolloutProc,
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

    def test_exited_process_is_retained_without_health_failure(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            instance, process = create_instance(
                Path(temp) / "one",
                61,
                "session-exited",
                False,
            )
            active = DiscoveryResult([process], {instance.instance_id: instance})
            empty = DiscoveryResult([], {})
            rollout = next(instance.paths.sessions_dir.glob("*.jsonl"))
            timestamp = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            with rollout.open("a") as handle:
                handle.write(
                    json.dumps(
                        {
                            "timestamp": timestamp,
                            "type": "response_item",
                            "payload": {
                                "type": "function_call",
                                "call_id": "call-exited",
                                "name": "exec_command",
                                "arguments": json.dumps({"cmd": "server --watch"}),
                            },
                        }
                    )
                    + "\n"
                )
                handle.write(
                    json.dumps(
                        {
                            "timestamp": timestamp,
                            "type": "response_item",
                            "payload": {
                                "type": "function_call_output",
                                "call_id": "call-exited",
                                "output": (
                                    "Script running with cell ID 888\n"
                                    "Wall time 1 seconds\nOutput:\nready\n"
                                ),
                            },
                        }
                    )
                    + "\n"
                )
            engine = MonitorEngine(
                0.1,
                30,
                900,
                discovery=SequencedDiscovery([active, active, empty]),
                sockets=FakeSockets([{}, {}, {}]),
                proc=FakeProc(),
                process_activity=FixedProcessActivity(
                    ProcessTreeActivity(
                        available=True,
                        sampled_at=time.time(),
                        child_count=1,
                        children=(
                            ChildProcessActivity(
                                ProcessIdentity(8880, 1), command="server", state="S"
                            ),
                        ),
                    )
                ),
            )
            engine.baseline()
            active_snapshot = engine.sample()
            self.assertFalse(active_snapshot.sessions[0].process_exited)
            self.assertEqual(active_snapshot.sessions[0].terminal_sessions[0].process_id, "888")
            exited = engine.sample()
            self.assertTrue(exited.sessions[0].process_exited)
            self.assertEqual(exited.sessions[0].network.state, NetworkState.CLOSED)
            self.assertTrue(
                any(event.kind == "PROCESS_EXITED" for event in exited.sessions[0].events)
            )
            self.assertEqual(exited.sessions[0].terminal_sessions, ())
            store_key = active_snapshot.sessions[0].session_identity
            retained = engine.terminals.summaries(store_key)
            self.assertEqual(retained[0].process_id, "888")
            self.assertTrue(retained[0].stale)
            self.assertEqual(exit_code(exited), 0)
            engine.close()

    def test_new_command_replaces_session_without_reusing_old_rollout(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            instance, process = create_instance(
                Path(temp) / "one",
                62,
                "session-before-new",
                False,
            )
            discovery = DiscoveryResult([process], {instance.instance_id: instance})
            old_rollout = next(instance.paths.sessions_dir.glob("*.jsonl"))
            proc = SwitchingRolloutProc([old_rollout])
            engine = MonitorEngine(
                0.1,
                30,
                900,
                discovery=FakeDiscovery(discovery),
                sockets=FakeSockets([{}, {}, {}]),
                proc=proc,
            )
            engine.baseline()
            before = engine.sample()
            self.assertEqual(proc.fd_reads, 1)
            self.assertEqual(before.sessions[0].session_id, "session-before-new")

            timestamp = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            new_rollout = instance.paths.sessions_dir / "rollout-session-after-new.jsonl"
            new_rollout.write_text(
                json.dumps(
                    {
                        "timestamp": timestamp,
                        "type": "session_meta",
                        "payload": {"id": "session-after-new"},
                    }
                )
                + "\n"
                + json.dumps(
                    {
                        "timestamp": timestamp,
                        "type": "response_item",
                        "payload": {
                            "type": "message",
                            "role": "user",
                            "content": [{"type": "input_text", "text": "new session task"}],
                        },
                    }
                )
                + "\n"
            )
            old_mtime = old_rollout.stat().st_mtime_ns
            os.utime(new_rollout, ns=(old_mtime + 1_000_000, old_mtime + 1_000_000))
            state = sqlite3.connect(instance.paths.state_db)
            state.execute(
                "INSERT INTO threads VALUES (?,?,?,?,?,?,?,?)",
                (
                    "session-after-new",
                    str(new_rollout),
                    str(instance.paths.codex_home),
                    "New session",
                    "gpt-test",
                    "high",
                    "new session task",
                    "new session task",
                ),
            )
            state.commit()
            state.close()
            # A short transition may expose both descriptors. The newer main
            # rollout must replace the still-existing cached path.
            proc.rollouts = [old_rollout, new_rollout]

            after = engine.sample()
            self.assertEqual(proc.fd_reads, 2)
            sessions = {session.session_id: session for session in after.sessions}
            current = sessions["session-after-new"]
            closed = sessions["session-before-new"]
            self.assertFalse(current.process_exited)
            self.assertEqual(current.process.rollout_path, str(new_rollout))
            self.assertTrue(closed.process_exited)
            self.assertEqual(closed.network.reason, "当前 Codex 窗口已切换到新会话")
            self.assertTrue(
                any(
                    event.kind == "SESSION_CLOSED" and event.summary == "会话已由 /new 关闭"
                    for event in closed.events
                )
            )
            engine.close()

    def test_resumed_session_clears_retained_exit_state(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            instance, process = create_instance(
                Path(temp) / "one",
                71,
                "session-resumed",
                False,
            )
            active = DiscoveryResult([process], {instance.instance_id: instance})
            empty = DiscoveryResult([], {})
            resumed_process = ProcessInfo(
                ProcessIdentity(72, 720),
                process.ppid,
                process.command,
                process.elapsed_seconds,
                process.cpu_percent,
                process.process_state,
                process.wait_channel,
                process.args,
                process.role,
                cwd=process.cwd,
                instance_id=process.instance_id,
                discovery_method=process.discovery_method,
            )
            resumed = DiscoveryResult(
                [resumed_process],
                {instance.instance_id: instance},
            )
            engine = MonitorEngine(
                0.1,
                30,
                900,
                discovery=SequencedDiscovery([active, active, empty, resumed]),
                sockets=FakeSockets([{}, {}, {}, {}]),
                proc=FakeProc(),
            )
            engine.baseline()
            engine.sample()
            self.assertTrue(engine.sample().sessions[0].process_exited)
            logs = sqlite3.connect(instance.paths.log_db)
            logs.execute(
                "INSERT INTO logs VALUES (2,?,?,?,?,?,?,?)",
                (
                    int(time.time()),
                    0,
                    "INFO",
                    "test",
                    "session-resumed",
                    "pid:72:uuid",
                    "resume",
                ),
            )
            logs.commit()
            logs.close()
            current = engine.sample().sessions[0]
            self.assertFalse(current.process_exited)
            self.assertTrue(any(event.kind == "PROCESS_RESUMED" for event in current.events))
            engine.close()
