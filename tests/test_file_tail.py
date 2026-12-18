"""Descriptor identities and regular file tailing."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from codexdeck.codex.file_tail import RegularFileTailCollector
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
