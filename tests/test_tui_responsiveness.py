from __future__ import annotations

import asyncio
import time
import unittest
from dataclasses import replace

from textual.widgets import ListView, RichLog

from codexdeck.models import (
    NormalizedEvent,
    TerminalCapability,
    TerminalChunk,
    TerminalSessionSummary,
)
from codexdeck.presentation.tui.responsiveness import ResponsivenessReport, ResponsivenessSample
from codexdeck.presentation.tui.textual_app import CodexDeckApp
from tests.test_tui import FakeEngine, make_snapshot


class ResponsivenessEvidenceTests(unittest.IsolatedAsyncioTestCase):
    def test_slow_callback_is_degraded_even_when_correctness_passes(self) -> None:
        report = ResponsivenessReport(
            cadence_seconds=0.1,
            correctness_passed=True,
            samples=(
                ResponsivenessSample(
                    "rollout_burst",
                    callback_latency_seconds=0.2,
                    event_loop_lag_seconds=0.01,
                    screen_update_seconds=0.02,
                ),
            ),
        )
        payload = report.as_dict()
        self.assertEqual(payload["correctness"], "PASS")
        self.assertEqual(payload["responsiveness"], "DEGRADED")
        self.assertIn("rollout_burst:callback_latency", payload["degraded_reasons"])
        self.assertEqual(payload["failure_threshold_seconds"], 0.5)

    def test_hard_threshold_or_correctness_failure_is_a_failure(self) -> None:
        slow = ResponsivenessReport(
            cadence_seconds=0.1,
            correctness_passed=True,
            samples=(ResponsivenessSample("freeze", 0.51, 0.0, 0.0),),
        )
        incorrect = ResponsivenessReport(0.1, correctness_passed=False, samples=())

        self.assertEqual(slow.responsiveness_status, "FAIL")
        self.assertEqual(incorrect.responsiveness_status, "FAIL")

    async def test_pilot_collects_high_load_responsiveness_evidence(self) -> None:
        snapshot = make_snapshot(20)
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)
        samples: list[ResponsivenessSample] = []

        def measure_lag():
            # Schedule before dispatch to capture synchronous work delaying the next loop turn.
            loop = asyncio.get_running_loop()
            ready = loop.create_future()
            start = loop.time()
            loop.call_soon(lambda: ready.set_result(loop.time() - start))
            return ready

        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            navigation = app.query_one("#session-list", ListView)

            refreshed = make_snapshot(20)
            refreshed.sessions[0].events = [
                NormalizedEvent(float(index), "WARNING", "warning", detail=f"burst {index}")
                for index in range(100)
            ]
            focused = app.focused
            scroll_y = navigation.scroll_y
            lag = measure_lag()
            started = time.perf_counter()
            app._apply_snapshot(refreshed)
            await pilot.pause()
            elapsed = time.perf_counter() - started
            samples.append(
                ResponsivenessSample(
                    "rollout_burst",
                    elapsed,
                    await lag,
                    elapsed,
                    focus_stable=app.focused is focused,
                    scroll_stable=navigation.scroll_y == scroll_y,
                    follow_stable=app.follow,
                    visible_update=any(
                        "burst 99" in line.text
                        for line in app.query_one("#activity-panel", RichLog).lines
                    ),
                )
            )

            before_key = app.selected_key
            lag = measure_lag()
            started = time.perf_counter()
            await pilot.press("down")
            await pilot.pause()
            key_elapsed = time.perf_counter() - started
            samples.append(
                ResponsivenessSample(
                    "navigation_update",
                    key_elapsed,
                    await lag,
                    key_elapsed,
                    key_to_visible_seconds=key_elapsed,
                    visible_update=app.selected_key != before_key,
                )
            )

            terminal = TerminalSessionSummary(
                "terminal-1",
                process_id="123",
                command="benchmark command",
                status="running",
                process_active=True,
                capability=TerminalCapability.POLL_TRANSCRIPT,
                chunks=(TerminalChunk("chunk-1", 1.0, text="ready\n"),),
            )
            terminal_snapshot = make_snapshot(20)
            selected = next(
                i for i, session in enumerate(terminal_snapshot.sessions)
                if session.key == app.selected_session.key
            )
            terminal_snapshot.sessions[selected].terminal_sessions = [terminal]
            lag = measure_lag()
            started = time.perf_counter()
            app._apply_snapshot(terminal_snapshot)
            await pilot.press("3")
            await pilot.pause()
            terminal_snapshot_2 = make_snapshot(20)
            terminal_snapshot_2.sessions[selected].terminal_sessions = [
                replace(
                    terminal,
                    chunks=terminal.chunks
                    + (TerminalChunk("chunk-2", 2.0, text="appended\n", sequence=2),),
                )
            ]
            app._apply_snapshot(terminal_snapshot_2)
            await pilot.pause()
            terminal_elapsed = time.perf_counter() - started
            output = app.query_one("#terminal-output", RichLog)
            samples.append(
                ResponsivenessSample(
                    "terminal_append",
                    terminal_elapsed,
                    await lag,
                    terminal_elapsed,
                    visible_update=any("appended" in line.text for line in output.lines),
                )
            )

            focused = app.focused
            lag = measure_lag()
            started = time.perf_counter()
            await pilot.resize_terminal(80, 24)
            await pilot.pause()
            await pilot.resize_terminal(120, 30)
            await pilot.pause()
            resize_elapsed = time.perf_counter() - started
            samples.append(
                ResponsivenessSample(
                    "narrow_resize",
                    resize_elapsed,
                    await lag,
                    resize_elapsed,
                    focus_stable=app.focused is focused,
                    visible_update=app.size.width == 120,
                )
            )

        # Pilot pause includes Textual's render synchronization; tolerate that harness
        # overhead while still failing a visible two-second freeze.
        report = ResponsivenessReport(
            0.1,
            correctness_passed=all(
                sample.visible_update and sample.focus_stable and sample.scroll_stable
                and sample.follow_stable for sample in samples
            ),
            samples=tuple(samples),
            failure_multiplier=20.0,
        )
        payload = report.as_dict()
        self.assertEqual(payload["correctness"], "PASS", samples)
        self.assertEqual(
            {sample["scenario"] for sample in payload["samples"]},
            {"rollout_burst", "navigation_update", "terminal_append", "narrow_resize"},
        )
        for sample in payload["samples"]:
            self.assertGreaterEqual(sample["callback_latency_seconds"], 0.0)
        self.assertNotEqual(payload["responsiveness"], "FAIL")


if __name__ == "__main__":
    unittest.main()
