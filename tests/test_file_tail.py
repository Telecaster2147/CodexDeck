"""Descriptor identities and regular file tailing."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from codexdeck.codex.file_tail import RegularFileTailCollector
from codexdeck.codex.terminal import TerminalStore
from codexdeck.models import ChildProcessActivity, ProcessIdentity, TerminalCapability


class FileTailTests(unittest.TestCase):
    """Descriptor identities and regular file tailing."""

    def test_regular_stdout_file_is_tailed_without_reading_pipe_or_device(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "workspace-a"
            workspace.mkdir()
            log = workspace / "server.log"
            log.write_text("ready\n")
            fd_dir = root / "proc" / "42" / "fd"
            fd_dir.mkdir(parents=True)
            (fd_dir / "1").symlink_to(log)
            (fd_dir / "2").symlink_to("pipe:[123]")
            child = ChildProcessActivity(ProcessIdentity(42, 7), command="server", state="S")
            collector = RegularFileTailCollector(root / "proc")

            first = collector.read("session", str(workspace), (child,), 1.0)
            with log.open("a") as handle:
                handle.write("request\n")
            second = collector.read("session", str(workspace), (child,), 2.0)
            closed = collector.read("session", str(workspace), (), 3.0)

        first_output = next(update for update in first if update.output)
        second_output = next(update for update in second if update.output)
        self.assertEqual(first_output.capability, TerminalCapability.FILE_TAIL)
        self.assertEqual(first_output.stream, "stdout")
        self.assertEqual(first_output.output, "ready\n")
        self.assertEqual(second_output.output, "request\n")
        self.assertTrue(any(update.status == "running" for update in first))
        self.assertEqual(len(closed), 1)
        self.assertEqual(closed[0].process_id, "os:42:7")
        self.assertEqual(closed[0].status, "completed")

    def test_regular_file_tail_deduplicates_shared_file_and_skips_observer_tree(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "workspace-a"
            workspace.mkdir()
            log = workspace / "shared.log"
            log.write_text("ready\n")
            for pid in (42, 43, 44, 50):
                fd_dir = root / "proc" / str(pid) / "fd"
                fd_dir.mkdir(parents=True)
                (fd_dir / "1").symlink_to(log)
            children = (
                ChildProcessActivity(ProcessIdentity(42, 7), command="worker", state="S"),
                ChildProcessActivity(
                    ProcessIdentity(43, 8), parent_pid=42, command="worker-child", state="S"
                ),
                ChildProcessActivity(
                    ProcessIdentity(44, 9), parent_pid=43, command="collector", state="S"
                ),
                ChildProcessActivity(
                    ProcessIdentity(50, 10), command="independent-worker", state="S"
                ),
            )
            collector = RegularFileTailCollector(root / "proc")

            with patch("codexdeck.codex.terminal_process.os.getpid", return_value=44):
                updates = collector.read("session", str(workspace), children, 1.0)

        active = [update for update in updates if update.status == "running"]
        outputs = [update for update in updates if update.output]
        self.assertEqual({update.process_id for update in active}, {"os:50:10"})
        self.assertEqual(len(outputs), 1)

    def test_regular_file_tail_preserves_utf8_split_across_reads(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "workspace-a"
            workspace.mkdir()
            log = workspace / "server.log"
            log.write_bytes("好".encode())
            fd_dir = root / "proc" / "42" / "fd"
            fd_dir.mkdir(parents=True)
            (fd_dir / "1").symlink_to(log)
            child = ChildProcessActivity(ProcessIdentity(42, 7), command="server")
            collector = RegularFileTailCollector(root / "proc", max_read_bytes=1)

            updates = [
                collector.read("session", str(workspace), (child,), float(index))
                for index in range(3)
            ]

        self.assertEqual(
            "".join(update.output for batch in updates for update in batch),
            "好",
        )

    def test_regular_file_tail_discards_descriptor_reuse_before_open(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "workspace-a"
            workspace.mkdir()
            allowed = workspace / "allowed.log"
            replacement = workspace / "replacement.log"
            allowed.write_text("allowed\n")
            replacement.write_text("replacement\n")
            descriptor = root / "proc" / "42" / "fd" / "1"
            descriptor.parent.mkdir(parents=True)
            descriptor.symlink_to(allowed)
            child = ChildProcessActivity(ProcessIdentity(42, 7), command="server")
            collector = RegularFileTailCollector(root / "proc")
            original_open = Path.open

            def replace_before_open(path: Path, *args: object, **kwargs: object):
                if path == descriptor:
                    path.unlink()
                    path.symlink_to(replacement)
                return original_open(path, *args, **kwargs)

            with patch.object(Path, "open", replace_before_open):
                updates = collector.read("session", str(workspace), (child,), 1.0)

        self.assertEqual(updates, ())
        self.assertEqual(collector.cursors, {})
        self.assertEqual(len(collector.diagnostics), 1)
        self.assertEqual(collector.diagnostics[0].reason, "opened_identity_mismatch")
        self.assertEqual(collector.diagnostics[0].fds, (1,))

    def test_regular_file_tail_scopes_cursor_to_process_start_time(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "workspace-a"
            workspace.mkdir()
            log = workspace / "server.log"
            log.write_text("first\n")
            descriptor = root / "proc" / "42" / "fd" / "1"
            descriptor.parent.mkdir(parents=True)
            descriptor.symlink_to(log)
            collector = RegularFileTailCollector(root / "proc")

            first = collector.read(
                "session",
                str(workspace),
                (ChildProcessActivity(ProcessIdentity(42, 7), command="server"),),
                1.0,
            )
            log.write_text("second\n")
            second = collector.read(
                "session",
                str(workspace),
                (ChildProcessActivity(ProcessIdentity(42, 8), command="server"),),
                2.0,
            )

        first_processes = {update.process_id for update in first}
        second_processes = {update.process_id for update in second}
        self.assertEqual(first_processes, {"os:42:7"})
        self.assertIn("os:42:8", second_processes)
        self.assertIn("os:42:7", second_processes)
        self.assertEqual(
            "".join(update.output for update in second if update.process_id == "os:42:8"),
            "second\n",
        )

    def test_regular_file_tail_inode_change_opens_a_new_terminal_generation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "workspace-a"
            workspace.mkdir()
            log = workspace / "server.log"
            log.write_text("first\n")
            descriptor = root / "proc" / "42" / "fd" / "1"
            descriptor.parent.mkdir(parents=True)
            descriptor.symlink_to(log)
            child = ChildProcessActivity(ProcessIdentity(42, 7), command="server")
            collector = RegularFileTailCollector(root / "proc")
            store = TerminalStore()

            store.apply("session", collector.read("session", str(workspace), (child,), 1.0))
            replacement = workspace / "replacement.log"
            replacement.write_text("second\n")
            replacement.replace(log)
            store.apply("session", collector.read("session", str(workspace), (child,), 2.0))

        summaries = store.summaries("session")
        self.assertEqual(len(summaries), 2)
        transcript_sets = [{chunk.text for chunk in item.chunks} for item in summaries]
        self.assertIn({"first\n"}, transcript_sets)
        self.assertIn({"second\n"}, transcript_sets)

    def test_regular_file_tail_proc_disappearance_does_not_publish_completion(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "workspace-a"
            workspace.mkdir()
            log = workspace / "server.log"
            log.write_text("first\n")
            descriptor = root / "proc" / "42" / "fd" / "1"
            descriptor.parent.mkdir(parents=True)
            descriptor.symlink_to(log)
            child = ChildProcessActivity(ProcessIdentity(42, 7), command="server")
            collector = RegularFileTailCollector(root / "proc")
            collector.read("session", str(workspace), (child,), 1.0)
            descriptor.unlink()

            updates = collector.read("session", str(workspace), (child,), 2.0)

        self.assertEqual(updates, ())
        self.assertIn("descriptor_unavailable", {item.reason for item in collector.diagnostics})
        self.assertTrue(collector.cursors)

    def test_regular_file_tail_diagnostics_are_bounded(self) -> None:
        collector = RegularFileTailCollector()
        for index in range(100):
            collector._diagnose(
                "session",
                float(index),
                42,
                7,
                {1},
                "opened_identity_mismatch",
            )

        self.assertEqual(len(collector.diagnostics), 64)
        self.assertEqual(collector.diagnostics[0].observed_at, 36.0)
