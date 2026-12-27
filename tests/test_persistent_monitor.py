"""Native Persistent-mode evidence and bounded clock.sleep observation."""

from __future__ import annotations

import time
import unittest
from unittest.mock import patch

from textual.widgets import Static

from codexdeck.codex.events import normalize_rollout_record
from codexdeck.models import NetworkEvidence, ObservationPulse, SessionHealth, SilenceState
from codexdeck.preferences import CodexDeckPreferences
from codexdeck.presentation.privacy import public_value
from codexdeck.presentation.tui.navigation import NavigationItem, session_status
from codexdeck.presentation.tui.textual_app import CodexDeckApp
from codexdeck.presentation.tui.theme import STATE_COLORS
from codexdeck.state_machine import SessionStateMachine
from tests.test_core import process
from tests.test_tui import FakeEngine, make_snapshot


class PersistentMonitorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.machine = SessionStateMachine(90_000)

    def record(self, timestamp: float, record_type: str, **payload: object) -> None:
        self.machine.ingest(
            "key",
            normalize_rollout_record(
                {"timestamp": timestamp, "type": record_type, "payload": payload},
                f"rollout:{timestamp}",
            ),
        )

    def derive(self, now: float) -> SessionHealth:
        return self.machine.derive(
            "key", process(), NetworkEvidence(), now, ObservationPulse(quiet_full_samples=3)
        )

    def test_native_sleep_expires_and_does_not_alert_mid_sleep(self) -> None:
        self.record(1, "event_msg", type="task_started", turn_id="turn")
        self.record(2, "turn_context", turn_id="turn", model="model", effort="persistent")
        self.record(
            3, "response_item", type="function_call", namespace="clock", name="sleep",
            call_id="sleep", arguments='{"duration_ms":300000}',
        )
        resting = self.derive(253)
        self.assertEqual(resting.process.reasoning_effort, "persistent")
        self.assertEqual(resting.resting_until, 303)
        self.assertEqual(resting.silence.state, SilenceState.NORMAL)
        self.assertEqual(resting.alert, "")
        with patch("codexdeck.presentation.tui.navigation.time.time", return_value=253):
            self.assertEqual(session_status(resting, "en"), "Resting · Wake in ~50s")
            self.assertEqual(session_status(resting, "zh"), "休息中 · 预计 50s 后唤醒")
        exported = public_value(resting)
        self.assertNotIn("resting_until", exported)
        self.assertNotIn("sleep_duration_ms", exported["events"][-1]["metadata"])
        self.assertEqual(self.derive(304).silence.state, SilenceState.NORMAL)
        self.assertEqual(self.derive(394).silence.state, SilenceState.STALL_SUSPECT)

    def test_extension_completion_clears_sleep_and_recovery_ends_with_turn(self) -> None:
        self.record(
            1, "event_msg", type="task_started", turn_id="turn",
            turn_attribution={"turn_id": "turn", "turn_trigger": "daemon_recovery"},
        )
        item = {"type": "Extension", "kind": "clock.sleep", "durationMs": 300_000, "id": "sleep"}
        self.record(2, "event_msg", type="item_started", turn_id="turn", item=item)
        running = self.derive(100)
        self.assertEqual(running.continuation_trigger, "daemon_recovery")
        self.assertEqual(running.resting_until, 302)
        self.record(101, "event_msg", type="item_completed", turn_id="turn", item=item)
        self.assertIsNone(self.derive(102).resting_until)
        self.record(103, "event_msg", type="task_complete", turn_id="turn")
        self.assertEqual(self.derive(104).continuation_trigger, "")

    def test_unqualified_sleep_and_malformed_duration_do_not_mask_stall(self) -> None:
        for namespace, duration in (("other", "300000"), ("clock", "true"), ("clock", "43200001")):
            with self.subTest(namespace=namespace, duration=duration):
                self.machine = SessionStateMachine(90_000)
                self.record(1, "event_msg", type="task_started", turn_id="turn")
                self.record(
                    2, "response_item", type="function_call", namespace=namespace, name="sleep",
                    call_id="sleep", arguments=f'{{"duration_ms":{duration}}}',
                )
                state = self.derive(300)
                self.assertIsNone(state.resting_until)
                self.assertEqual(state.silence.state, SilenceState.STALL_SUSPECT)


class PersistentInspectorTests(unittest.IsolatedAsyncioTestCase):
    async def test_runtime_mode_and_recovery_receipt_are_displayed_on_narrow_screen(self) -> None:
        snapshot = make_snapshot(1)
        session = snapshot.sessions[0]
        session.process.reasoning_effort = "persistent"
        session.continuation_trigger = "daemon_recovery"
        session.resting_until = time.time() + 300

        class Dashboard(CodexDeckApp):
            @staticmethod
            def recovery_label(thread_id: str, language: str) -> str:
                if thread_id == session.session_id and language == "en":
                    return "Restored"
                return ""

        app = Dashboard(
            FakeEngine(snapshot), snapshot, sampling=False,
            preferences=CodexDeckPreferences(language="en"),
        )
        async with app.run_test(size=(56, 24)) as pilot:
            await pilot.pause()
            await pilot.press("enter", "1")
            await pilot.pause()
            mode = app.query_one("#session-mode", Static)
            self.assertTrue(mode.display)
            self.assertGreater(mode.size.height, 0)
            self.assertEqual(
                str(mode.render()), "Native daemon recovery · Persistent · Budget unknown · Restored"
            )
            mode_text = mode.content
            spans = {mode_text.plain[s.start : s.end]: str(s.style) for s in mode_text.spans}
            self.assertIn("bold", spans.get("Native daemon recovery", ""))
            self.assertIn("bold", spans.get("Persistent", ""))
            self.assertIn(STATE_COLORS["muted"], spans.get("Budget unknown", ""))
            self.assertIn(STATE_COLORS["success"], spans.get("Restored", ""))
            status = app.query_one("#health-strip", Static)
            self.assertIn("Resting · Wake in ~", str(status.render()))
            await pilot.press("escape")
            await pilot.pause()
            row = next(item for item in app.query(NavigationItem) if item.kind == "session")
            row_plain = row.query_one(Static).content.plain
            self.assertIn("Resting · Wake in ~", row_plain)
            self.assertNotIn("Idle", row_plain)
