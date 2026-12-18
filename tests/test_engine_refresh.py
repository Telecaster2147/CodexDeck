"""Fast refresh and published snapshot invariants."""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

from codexdeck.codex.processes import DiscoveryResult
from codexdeck.engine import MonitorEngine
from codexdeck.models import (
    ChildProcessActivity,
    LifecycleState,
    ProcessIdentity,
    ProcessTreeActivity,
)
from codexdeck.presentation.projection import primitive_value
from tests.test_engine import (
    FakeDiscovery,
    FakeProc,
    FakeSockets,
    FixedProcessActivity,
    create_instance,
)


class RefreshTests(unittest.TestCase):
    """Fast refresh and published snapshot invariants."""

    def test_fast_event_refresh_observes_tool_start_without_full_sampling(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            instance, process = create_instance(Path(temp) / "one", 44, "session-fast", False)
            discovery = FakeDiscovery(DiscoveryResult([process], {instance.instance_id: instance}))
            sockets = FakeSockets([{}, {}])
            engine = MonitorEngine(
                2.0,
                30,
                900,
                discovery=discovery,
                sockets=sockets,
                proc=FakeProc(),
            )
            engine.baseline()
            snapshot = engine.sample()
            self.assertIs(engine.refresh_events(snapshot), snapshot)
            discovery_calls = discovery.calls
            socket_calls = sockets.calls

            def forbidden(*args, **kwargs):
                self.fail("fast path invoked full collector")

            engine.terminal_files.read = forbidden  # type: ignore[method-assign]
            engine.process_activity.snapshot = forbidden  # type: ignore[method-assign]
            engine.codex_configs.read = forbidden  # type: ignore[method-assign]
            engine._store_for = forbidden  # type: ignore[method-assign]
            engine.snapshot_publisher.publish = forbidden  # type: ignore[method-assign]
            rollout = Path(snapshot.sessions[0].process.rollout_path)
            timestamp = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            with rollout.open("a") as handle:
                handle.write(
                    json.dumps(
                        {
                            "timestamp": timestamp,
                            "type": "response_item",
                            "payload": {
                                "type": "custom_tool_call",
                                "call_id": "call-fast",
                                "name": "write_file",
                            },
                        }
                    )
                    + "\n"
                )

            running = engine.refresh_events(snapshot)

            self.assertEqual(running.sessions[0].lifecycle, LifecycleState.RUNNING_TOOL)
            self.assertEqual(running.sessions[0].phase, "工具正在运行")
            self.assertEqual(running.sessions[0].current_operation.label, "写入文件")
            self.assertEqual(running.sessions[0].current_operation.category, "write")
            self.assertEqual(
                running.sessions[0].tool_executions[-1].tool_name,
                "write_file",
            )
            self.assertEqual(discovery.calls, discovery_calls)
            self.assertEqual(sockets.calls, socket_calls)

            with rollout.open("a") as handle:
                handle.write(
                    json.dumps(
                        {
                            "timestamp": timestamp,
                            "type": "response_item",
                            "payload": {
                                "type": "custom_tool_call_output",
                                "call_id": "call-fast",
                            },
                        }
                    )
                    + "\n"
                )
            completed = engine.refresh_events(running)

            self.assertEqual(completed.sessions[0].phase, "工具已返回")
            self.assertEqual(
                completed.sessions[0].tool_executions[-1].display_name,
                "写入文件",
            )
            self.assertEqual(
                completed.sessions[0].tool_executions[-1].tool_name,
                "write_file",
            )
            self.assertEqual(discovery.calls, discovery_calls)
            self.assertEqual(sockets.calls, socket_calls)
            engine.close()

    def test_unchanged_fast_refresh_preserves_published_snapshot_value(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            instance, process = create_instance(Path(temp) / "one", 144, "session-unchanged", False)
            engine = MonitorEngine(
                2.0,
                30,
                900,
                discovery=FakeDiscovery(
                    DiscoveryResult([process], {instance.instance_id: instance})
                ),
                sockets=FakeSockets([{}, {}]),
                proc=FakeProc(),
            )
            engine.baseline()
            snapshot = engine.sample()
            published = primitive_value(snapshot)

            refreshed = engine.refresh_events(snapshot)

            self.assertIs(refreshed, snapshot)
            self.assertEqual(primitive_value(snapshot), published)
            engine.close()

    def test_changed_fast_refresh_does_not_mutate_previous_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            instance, process = create_instance(Path(temp) / "one", 145, "session-changed", False)
            engine = MonitorEngine(
                2.0,
                30,
                900,
                discovery=FakeDiscovery(
                    DiscoveryResult([process], {instance.instance_id: instance})
                ),
                sockets=FakeSockets([{}, {}]),
                proc=FakeProc(),
            )
            engine.baseline()
            snapshot = engine.sample()
            published = primitive_value(snapshot)
            rollout = Path(snapshot.sessions[0].process.rollout_path)
            with rollout.open("a") as handle:
                handle.write(
                    json.dumps(
                        {
                            "timestamp": datetime.now(timezone.utc).isoformat(),
                            "type": "event_msg",
                            "payload": {"type": "thread_goal_updated"},
                        }
                    )
                    + "\n"
                )

            refreshed = engine.refresh_events(snapshot)

            self.assertIsNot(refreshed, snapshot)
            self.assertGreater(
                refreshed.sessions[0].observation.rollout_bytes_delta,
                0,
            )
            self.assertEqual(primitive_value(snapshot), published)
            engine.close()

    def test_full_sample_does_not_mutate_previous_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            instance, process = create_instance(
                Path(temp) / "one", 245, "session-full-sample", False
            )
            engine = MonitorEngine(
                2.0,
                30,
                900,
                discovery=FakeDiscovery(
                    DiscoveryResult([process], {instance.instance_id: instance})
                ),
                sockets=FakeSockets([{}, {}, {}]),
                proc=FakeProc(),
            )
            engine.baseline()
            snapshot = engine.sample()
            published = primitive_value(snapshot)

            refreshed = engine.sample()

            self.assertIsNot(refreshed, snapshot)
            self.assertEqual(primitive_value(snapshot), published)
            engine.close()

    def test_fast_refresh_publishes_rollout_growth_without_timeline_event(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            instance, process = create_instance(Path(temp) / "one", 45, "session-growth", False)
            discovery = FakeDiscovery(DiscoveryResult([process], {instance.instance_id: instance}))
            sockets = FakeSockets([{}, {}])
            engine = MonitorEngine(
                2.0,
                30,
                900,
                discovery=discovery,
                sockets=sockets,
                proc=FakeProc(),
            )
            engine.baseline()
            snapshot = engine.sample()
            event_count = len(snapshot.sessions[0].events)
            discovery_calls = discovery.calls
            socket_calls = sockets.calls
            rollout = Path(snapshot.sessions[0].process.rollout_path)
            with rollout.open("a") as handle:
                handle.write(
                    json.dumps(
                        {
                            "timestamp": datetime.now(timezone.utc).isoformat(),
                            "type": "event_msg",
                            "payload": {"type": "thread_goal_updated"},
                        }
                    )
                    + "\n"
                )

            refreshed = engine.refresh_events(snapshot)

            self.assertIsNot(refreshed, snapshot)
            self.assertEqual(len(refreshed.sessions[0].events), event_count)
            self.assertGreater(
                refreshed.sessions[0].observation.rollout_bytes_delta,
                0,
            )
            self.assertEqual(discovery.calls, discovery_calls)
            self.assertEqual(sockets.calls, socket_calls)
            engine.close()

    def test_fast_refresh_appends_background_terminal_poll_output(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            instance, process = create_instance(Path(temp) / "one", 46, "session-terminal", False)
            discovery = FakeDiscovery(DiscoveryResult([process], {instance.instance_id: instance}))
            sockets = FakeSockets([{}, {}])
            activity = ProcessTreeActivity(
                available=True,
                sampled_at=time.time() + 60,
                child_count=1,
                children=(
                    ChildProcessActivity(ProcessIdentity(7770, 1), command="server", state="S"),
                ),
            )
            engine = MonitorEngine(
                2.0,
                30,
                900,
                discovery=discovery,
                sockets=sockets,
                proc=FakeProc(),
                process_activity=FixedProcessActivity(activity),
            )
            engine.baseline()
            snapshot = engine.sample()
            discovery_calls = discovery.calls
            socket_calls = sockets.calls
            rollout = Path(snapshot.sessions[0].process.rollout_path)
            timestamp = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

            def append(payload: dict[str, object]) -> None:
                with rollout.open("a") as handle:
                    handle.write(
                        json.dumps(
                            {"timestamp": timestamp, "type": "response_item", "payload": payload}
                        )
                        + "\n"
                    )

            append(
                {
                    "type": "function_call",
                    "call_id": "call-start",
                    "name": "exec_command",
                    "arguments": json.dumps({"cmd": "server --watch", "workdir": "/workspace-a"}),
                }
            )
            append(
                {
                    "type": "function_call_output",
                    "call_id": "call-start",
                    "output": (
                        "Script running with cell ID 777\nWall time 1 seconds\nOutput:\nready\n"
                    ),
                }
            )
            running = engine.refresh_events(snapshot)

            self.assertEqual(running.sessions[0].terminal_sessions, ())
            store_key = running.sessions[0].session_identity
            retained = engine.terminals.summaries(store_key)
            self.assertEqual(retained[0].process_id, "777")
            self.assertEqual(retained[0].chunks[0].text, "ready\n")
            self.assertFalse(retained[0].process_active)
            self.assertEqual(discovery.calls, discovery_calls)
            self.assertEqual(sockets.calls, socket_calls)

            confirmed = engine.sample()
            terminal = confirmed.sessions[0].terminal_sessions[0]
            self.assertEqual(terminal.process_id, "777")
            self.assertEqual(terminal.status, "running")
            self.assertTrue(terminal.process_active)
            discovery_calls = discovery.calls
            socket_calls = sockets.calls

            append(
                {
                    "type": "function_call",
                    "call_id": "call-poll",
                    "name": "write_stdin",
                    "arguments": json.dumps({"session_id": 777, "chars": ""}),
                }
            )
            append(
                {
                    "type": "function_call_output",
                    "call_id": "call-poll",
                    "output": "request complete\n",
                }
            )
            refreshed = engine.refresh_events(confirmed)

            terminal = refreshed.sessions[0].terminal_sessions[0]
            self.assertEqual(terminal.status, "running")
            self.assertEqual(
                "".join(chunk.text for chunk in terminal.chunks),
                "ready\nrequest complete\n",
            )
            self.assertEqual(discovery.calls, discovery_calls)
            self.assertEqual(sockets.calls, socket_calls)
            engine.close()
