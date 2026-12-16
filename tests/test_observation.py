from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from codexdeck.codex.process_activity import ProcessActivityCollector
from codexdeck.codex.rollout import RolloutActivity, RolloutReader
from codexdeck.engine import MonitorEngine
from codexdeck.models import (
    LifecycleState,
    NetworkEvidence,
    NetworkState,
    NormalizedEvent,
    ObservationPulse,
    ProcessIdentity,
    ProcessInfo,
    ProcessTreeActivity,
    SessionHealth,
    SilenceState,
)
from codexdeck.state_machine import SessionStateMachine


def _process() -> ProcessInfo:
    return ProcessInfo(
        ProcessIdentity(100, 1000),
        1,
        "codex",
        10,
        0.0,
        "S",
        "wait",
        "codex",
        "session",
        cwd="workspace-a",
        instance_id="INSTANCE_ID",
        session_id="SESSION_ID",
    )


def _stat(pid: int, ppid: int, start: int, utime: int, stime: int, state: str = "S") -> str:
    fields = [state, str(ppid), *("0" for _ in range(9)), str(utime), str(stime)]
    fields.extend("0" for _ in range(6))
    fields.append(str(start))
    fields.extend("0" for _ in range(8))
    return f"{pid} (proc-{pid}) " + " ".join(fields) + "\n"


def _write_proc(
    root: Path,
    pid: int,
    *,
    ppid: int,
    start: int,
    utime: int,
    stime: int,
    io_bytes: int,
    io_operations: int = 0,
    children: str = "",
    cmdline: bytes = b"",
) -> None:
    directory = root / str(pid)
    (directory / "task" / str(pid)).mkdir(parents=True, exist_ok=True)
    (directory / "stat").write_text(_stat(pid, ppid, start, utime, stime))
    (directory / "io").write_text(
        f"rchar: {io_bytes}\nwchar: {io_bytes}\nread_bytes: 0\nwrite_bytes: 0\n"
        f"syscr: {io_operations}\nsyscw: {io_operations}\n"
    )
    (directory / "status").write_text(
        "Threads:\t2\nvoluntary_ctxt_switches:\t3\nnonvoluntary_ctxt_switches:\t1\n"
    )
    (directory / "task" / str(pid) / "children").write_text(children)
    if cmdline:
        (directory / "cmdline").write_bytes(cmdline)


def _write_thread_children(root: Path, pid: int, tid: int, children: str) -> None:
    directory = root / str(pid) / "task" / str(tid)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "children").write_text(children)


class RolloutActivityTests(unittest.TestCase):
    def test_growth_and_partial_line_are_reported_without_normalized_events(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "rollout.jsonl"
            reader = RolloutReader()
            path.write_text('{"type":"event_msg","payload":{"type":"thread_goal_updated"}}\n')
            first = reader.read_with_activity(path)
            self.assertEqual(first.events, ())
            self.assertGreater(first.activity.bytes_read, 0)
            self.assertEqual(first.activity.complete_record_count, 1)
            self.assertEqual(first.activity.normalized_count, 0)

            with path.open("ab") as handle:
                handle.write(b'{"type":"event_msg"')
            partial = reader.read_with_activity(path)
            self.assertTrue(partial.activity.changed)
            self.assertGreater(partial.activity.partial_bytes, 0)
            self.assertEqual(partial.events, ())

            with path.open("ab") as handle:
                handle.write(b',"payload":{"type":"thread_goal_updated"}}\n')
            completed = reader.read_with_activity(path)
            self.assertEqual(completed.activity.partial_bytes, 0)
            self.assertEqual(completed.activity.complete_record_count, 1)


class ProcessActivityTests(unittest.TestCase):
    def test_cpu_io_and_child_tree_are_aggregated_from_proc_deltas(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "uptime").write_text("1000.0 0.0\n")
            _write_proc(
                root,
                100,
                ppid=1,
                start=1000,
                utime=10,
                stime=5,
                io_bytes=100,
            )
            collector = ProcessActivityCollector(root)
            first = collector.snapshot(ProcessIdentity(100, 1000))
            self.assertTrue(first.available)
            self.assertFalse(first.active)

            _write_proc(
                root,
                100,
                ppid=1,
                start=1000,
                utime=30,
                stime=10,
                io_bytes=300,
                io_operations=10,
                children="200",
            )
            _write_proc(
                root,
                200,
                ppid=100,
                start=2000,
                utime=1,
                stime=1,
                io_bytes=20,
                io_operations=2,
            )
            second = collector.snapshot(ProcessIdentity(100, 1000))
            self.assertTrue(second.active)
            self.assertGreater(second.cpu_seconds_delta, 0)
            self.assertGreater(second.io_bytes_delta, 0)
            self.assertGreater(second.io_operations_delta, 0)
            self.assertEqual(second.child_count, 1)
            self.assertEqual(second.children_created, 1)
            self.assertEqual(second.children[0].command, "proc-200")

    def test_child_command_uses_proc_cmdline_when_available(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "uptime").write_text("1000.0 0.0\n")
            _write_proc(
                root,
                100,
                ppid=1,
                start=1000,
                utime=0,
                stime=0,
                io_bytes=0,
                children="200",
            )
            _write_proc(
                root,
                200,
                ppid=100,
                start=2000,
                utime=0,
                stime=0,
                io_bytes=0,
                cmdline=b"/bin/bash\0-c\0python worker.py\0",
            )

            snapshot = ProcessActivityCollector(root).snapshot(ProcessIdentity(100, 1000))

            self.assertEqual(snapshot.children[0].command, "/bin/bash -c python worker.py")

    def test_child_command_keeps_command_after_large_sandbox_prefix(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "uptime").write_text("1000.0 0.0\n")
            _write_proc(
                root,
                100,
                ppid=1,
                start=1000,
                utime=0,
                stime=0,
                io_bytes=0,
                children="200",
            )
            sandbox_setup = " ".join(f"restore-variable-{index}" for index in range(700))
            background_command = "python worker.py --watch"
            cmdline = (
                b"codex-linux-sandbox\0/bin/bash\0-c\0"
                + sandbox_setup.encode()
                + b"\0/bin/bash\0-c\0"
                + background_command.encode()
                + b"\0"
            )
            self.assertGreater(len(cmdline), 8 * 1024)
            _write_proc(
                root,
                200,
                ppid=100,
                start=2000,
                utime=0,
                stime=0,
                io_bytes=0,
                cmdline=cmdline,
            )

            snapshot = ProcessActivityCollector(root).snapshot(ProcessIdentity(100, 1000))

            self.assertIn(background_command, snapshot.children[0].command)

    def test_children_started_by_non_leader_thread_are_included(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "uptime").write_text("1000.0 0.0\n")
            _write_proc(
                root,
                100,
                ppid=1,
                start=1000,
                utime=0,
                stime=0,
                io_bytes=0,
            )
            _write_thread_children(root, 100, 101, "200")
            _write_proc(
                root,
                200,
                ppid=100,
                start=2000,
                utime=0,
                stime=0,
                io_bytes=0,
                cmdline=b"/bin/bash\0-lc\0while :; do sleep 30; done\0",
            )

            snapshot = ProcessActivityCollector(root).snapshot(ProcessIdentity(100, 1000))

            self.assertEqual(snapshot.child_count, 1)
            self.assertEqual(snapshot.children[0].identity.pid, 200)
            self.assertEqual(snapshot.children[0].parent_pid, 100)
            self.assertIn("while :; do sleep 30; done", snapshot.children[0].command)


class ProbeHealthTests(unittest.TestCase):
    def setUp(self) -> None:
        self.process = _process()
        self.process.rollout_path = "thread.jsonl"
        self.process.shared_thread_owner = True
        self.session = SessionHealth("instance", "thread", self.process)

    def sample(self, now, *, file=True, full=True, discovery=False, tcp=False, events=None):
        pulse = MonitorEngine._observation_pulse(
            self.session, self.process, events or [],
            RolloutActivity(self.process.rollout_path, now, available=file),
            NetworkEvidence(), None, full_sample=full,
            process_stale=discovery, network_stale=tcp,
        )
        self.session.observation = pulse
        return pulse

    def test_shared_probes_are_not_required_or_attributed(self) -> None:
        for now in (1, 10, 20, 30):
            pulse = self.sample(now, tcp=True)
            self.assertFalse(pulse.collector_stale)
            self.assertFalse(pulse.process_activity.available)
            self.assertEqual(pulse.probe_failure_count, 0)
        self.assertEqual(self.session.observation.quiet_full_samples, 4)

    def test_missing_rollout_requires_three_full_samples_and_ten_seconds(self) -> None:
        for now in (1, 2, 3, 10):
            pulse = self.sample(now, file=False)
            self.assertFalse(pulse.collector_stale)
            self.assertEqual(pulse.quiet_full_samples, 0)
        self.assertTrue(self.sample(11, file=False).collector_stale)
        self.assertFalse(self.sample(12, full=False).collector_stale)
        self.assertEqual(self.sample(13, file=False).probe_failure_count, 1)

    def test_fast_pass_does_not_clear_or_increment_discovery_failure(self) -> None:
        self.sample(1, discovery=True)
        self.assertEqual(self.sample(6, full=False).probe_failure_count, 1)
        self.assertFalse(self.sample(12, discovery=True).collector_stale)
        self.assertTrue(self.sample(13, discovery=True).collector_stale)
        self.assertTrue(self.sample(14, full=False).collector_stale)
        event = NormalizedEvent(15, "MODEL_PROGRESS", "progress")
        self.assertFalse(self.sample(15, full=False, events=[event]).collector_stale)

    def test_dedicated_process_missing_with_and_without_file(self) -> None:
        self.process.shared_thread_owner = False
        for now in (1, 6, 11):
            pulse = self.sample(now)
            self.assertFalse(pulse.collector_stale)
            self.assertEqual(pulse.quiet_full_samples, 0)
        self.process.rollout_path = ""
        for now in (12, 17, 22):
            self.sample(now, file=False)
        self.assertTrue(self.session.observation.collector_stale)
        self.process.activity = ProcessTreeActivity(available=True)
        self.assertFalse(self.sample(23, file=False).collector_stale)


class SilenceAssessmentTests(unittest.TestCase):
    def _derive(
        self,
        lifecycle_event: NormalizedEvent,
        pulse: ObservationPulse,
        now: float,
        network: NetworkState = NetworkState.IDLE,
    ):
        machine = SessionStateMachine(900)
        machine.ingest("key", [lifecycle_event])
        return machine.derive(
            "key",
            _process(),
            NetworkEvidence(network),
            now,
            observation=pulse,
        )

    def test_quiet_active_unknown_stall_and_observer_blind_are_distinct(self) -> None:
        now = 500.0
        event = NormalizedEvent(now - 130, "MODEL_PROGRESS", "progress")
        active = self._derive(
            event,
            ObservationPulse(
                last_network_progress_at=now - 2,
                network_probe_at=now,
                process_probe_at=now,
                rollout_probe_at=now,
                process_activity=ProcessTreeActivity(available=True),
            ),
            now,
        )
        self.assertEqual(active.silence.state, SilenceState.QUIET_ACTIVE)

        unknown = self._derive(
            NormalizedEvent(now - 40, "MODEL_PROGRESS", "progress"),
            ObservationPulse(
                quiet_full_samples=1,
                process_activity=ProcessTreeActivity(available=True),
            ),
            now,
        )
        self.assertEqual(unknown.silence.state, SilenceState.QUIET_UNKNOWN)

        stalled = self._derive(
            event,
            ObservationPulse(
                quiet_full_samples=2,
                process_activity=ProcessTreeActivity(available=True),
            ),
            now,
        )
        self.assertEqual(stalled.lifecycle, LifecycleState.GENERATING)
        self.assertEqual(stalled.silence.state, SilenceState.STALL_SUSPECT)

        severe = self._derive(
            NormalizedEvent(now - 310, "MODEL_PROGRESS", "progress"),
            ObservationPulse(
                quiet_full_samples=2,
                process_activity=ProcessTreeActivity(available=True),
            ),
            now,
        )
        self.assertEqual(severe.silence.severity, "severe")
        self.assertEqual(severe.alert_level, "严重")

        historical = self._derive(
            event,
            ObservationPulse(
                quiet_full_samples=2,
                silence_baseline_samples=5,
                silence_p95_seconds=100,
                process_activity=ProcessTreeActivity(available=True),
            ),
            now,
        )
        self.assertEqual(historical.silence.state, SilenceState.QUIET_UNKNOWN)

        blind = self._derive(
            event,
            ObservationPulse(
                collector_stale=True,
                collector_stale_reason="process collector stale",
            ),
            now,
        )
        self.assertEqual(blind.silence.state, SilenceState.OBSERVER_BLIND)

    def test_waiting_upstream_requires_idle_established_evidence(self) -> None:
        now = 100.0
        waiting = self._derive(
            NormalizedEvent(now - 40, "REQUEST_SENT", "request"),
            ObservationPulse(
                quiet_full_samples=2,
                process_activity=ProcessTreeActivity(available=True),
            ),
            now,
        )
        self.assertEqual(waiting.silence.state, SilenceState.WAITING_UPSTREAM)


if __name__ == "__main__":
    unittest.main()
