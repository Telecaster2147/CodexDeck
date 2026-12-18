import json
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from codexdeck.codex.processes import DiscoveryResult
from codexdeck.engine import MonitorEngine
from codexdeck.models import LifecycleState
from tests.test_engine import FakeDiscovery, FakeSockets, SwitchingRolloutProc, create_instance


class RefreshBudgetTests(unittest.TestCase):
    def test_exhausted_budget_makes_progress_for_every_stream_and_drains_in_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            instance, process = create_instance(Path(tmp), 101, "first", False)
            first = instance.paths.sessions_dir / "rollout-first.jsonl"
            second = first.with_name("rollout-second.jsonl")
            second.write_text(first.read_text().replace("first", "second"))
            discovery = DiscoveryResult(
                [replace(process, role="app-server")], {instance.instance_id: instance},
            )
            engine = MonitorEngine(
                2, 30, 900, discovery=FakeDiscovery(discovery),
                sockets=FakeSockets([{}]), proc=SwitchingRolloutProc([first, second]),
            )
            self.addCleanup(engine.close)
            initial = engine.prepare_initial_snapshot()
            for path in (first, second):
                with path.open("a") as stream:
                    for kind in ("agent_reasoning", "task_complete"):
                        stream.write(json.dumps({
                            "timestamp": time.time(), "type": "event_msg",
                            "payload": {"type": kind, "text": "progress"},
                        }) + "\n")
            with patch("codexdeck.engine_refresh.MAX_INGRESS_PARSE_SECONDS", 0):
                partial = engine.refresh_events(initial)
            self.assertEqual(len(partial.sessions), 2)
            for session in partial.sessions:
                self.assertEqual(session.events[-1].kind, "REASONING_SUMMARY")
                self.assertTrue(engine.machine.coverage_backlog[session.session_identity])
            done = engine.refresh_events(partial)
            for session in done.sessions:
                self.assertEqual(session.lifecycle, LifecycleState.COMPLETED)
                self.assertFalse(engine.machine.coverage_backlog[session.session_identity])
            self.assertIs(engine.refresh_events(done), done)
