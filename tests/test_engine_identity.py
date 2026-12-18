"""Shared daemon and per-thread evidence isolation."""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from codexdeck.codex.processes import DiscoveryResult
from codexdeck.engine import MonitorEngine
from codexdeck.models import ChildProcessActivity, ProcessIdentity, ProcessTreeActivity
from tests.test_engine import (
    FakeDiscovery,
    FakeSockets,
    FixedProcessActivity,
    SharedRolloutProc,
    create_instance,
)


class EngineIdentityTests(unittest.TestCase):
    """Shared daemon and per-thread evidence isolation."""

    def test_shared_app_server_matches_only_protocol_owned_background_terminal(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            instance, process = create_instance(Path(temp) / "home", 102, "session-a", False)
            path = instance.paths.sessions_dir / "rollout-session-a.jsonl"
            timestamp = datetime.now(timezone.utc).isoformat()
            records = [
                {"timestamp": timestamp, "type": "response_item", "payload": {
                    "type": "function_call", "name": "exec_command", "call_id": "call-a",
                    "arguments": json.dumps({"cmd": "printf fixture-output", "workdir": "workspace-a"}),
                }},
                {"timestamp": timestamp, "type": "response_item", "payload": {
                    "type": "function_call_output", "call_id": "call-a",
                    "output": {"wall_time_seconds": 0.1, "session_id": 73001,
                               "output": "fixture-output\n"},
                }},
            ]
            with path.open("a") as handle:
                handle.write("".join(json.dumps(record) + "\n" for record in records))
            engine = MonitorEngine(
                2.0, 30, 900,
                discovery=FakeDiscovery(DiscoveryResult(
                    [replace(process, role="app-server")], {instance.instance_id: instance},
                )),
                sockets=FakeSockets([{}]), proc=SharedRolloutProc(path),
                process_activity=FixedProcessActivity(ProcessTreeActivity(
                    available=True, sampled_at=time.time(), children=(
                        ChildProcessActivity(
                            ProcessIdentity(73002, 10), command="printf fixture-output", state="S",
                        ),
                        ChildProcessActivity(
                            ProcessIdentity(73003, 10), command="unrelated-command", state="S",
                        ),
                    ),
                )),
            )
            snapshot = engine.prepare_initial_snapshot()
            terminal = snapshot.sessions[0].terminal_sessions[0]
            self.assertEqual(terminal.process_id, "73001")
            self.assertTrue(terminal.process_active)
            self.assertEqual(terminal.command, "printf fixture-output")
            self.assertEqual(len(engine.sample().sessions[0].terminal_sessions), 1)
