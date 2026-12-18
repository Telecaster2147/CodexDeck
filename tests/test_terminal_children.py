"""Nested commands and child process correlation."""

from __future__ import annotations

import unittest

from codexdeck.codex.terminal import TerminalStore
from codexdeck.models import ChildProcessActivity, ProcessIdentity, TerminalCapability


class ChildReconciliationTests(unittest.TestCase):
    """Nested commands and child process correlation."""

    def test_process_reconciliation_publishes_unbackfilled_background_job_roots(
        self,
    ) -> None:
        store = TerminalStore()
        children = (
            ChildProcessActivity(
                ProcessIdentity(100, 10),
                parent_pid=1,
                command="bwrap --new-session -- python",
                state="S",
                elapsed_seconds=60.0,
            ),
            ChildProcessActivity(
                ProcessIdentity(101, 11),
                parent_pid=100,
                command="bash -c .venv/bin/python -m unittest tests.test_tui -q",
                state="S",
            ),
            ChildProcessActivity(
                ProcessIdentity(102, 12),
                parent_pid=101,
                command=".venv/bin/python -m unittest tests.test_tui -q",
                state="S",
            ),
            ChildProcessActivity(
                ProcessIdentity(200, 20),
                parent_pid=1,
                command="codex-linux-sandbox -- sleep 600",
                state="S",
                elapsed_seconds=60.0,
            ),
            ChildProcessActivity(
                ProcessIdentity(201, 21),
                parent_pid=200,
                command="sleep 600",
                state="S",
            ),
            ChildProcessActivity(
                ProcessIdentity(300, 30),
                parent_pid=1,
                command="codex-code-mode-host",
                state="S",
            ),
        )

        self.assertTrue(
            store.reconcile_children(
                "session",
                children,
                30.0,
                workspace="/workspace",
            )
        )
        current = store.current_summaries("session")
        self.assertEqual(len(current), 2)
        self.assertEqual(
            {item.process_id for item in current},
            {"os:100:10", "os:200:20"},
        )
        self.assertEqual(
            {item.command for item in current},
            {
                ".venv/bin/python -m unittest tests.test_tui -q",
                "sleep 600",
            },
        )
        self.assertTrue(
            all(item.capability == TerminalCapability.METADATA_ONLY for item in current)
        )
        self.assertTrue(all(item.source == "process" for item in current))
        self.assertTrue(all(item.cwd == "/workspace" for item in current))

        self.assertTrue(store.reconcile_children("session", (children[-1],), 31.0))
        self.assertEqual(store.current_summaries("session"), [])
