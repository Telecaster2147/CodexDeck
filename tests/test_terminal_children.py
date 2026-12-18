"""Nested commands and child process correlation."""

from __future__ import annotations

import unittest

from codexdeck.codex.terminal import TerminalStore, TerminalUpdate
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

    def test_process_reconciliation_matches_shell_wrapped_command(self) -> None:
        store = TerminalStore()
        store.apply(
            "session",
            (
                TerminalUpdate(
                    "running",
                    1.0,
                    process_id="cell-1",
                    command="python worker.py",
                    status="running",
                    terminal_candidate=True,
                ),
            ),
        )
        child = ChildProcessActivity(
            ProcessIdentity(42, 7),
            command="/bin/bash -c python worker.py",
            state="S",
        )

        store.reconcile_children("session", (child,), 2.0)

        terminal = store.current_summaries("session")[0]
        self.assertEqual(terminal.process_id, "cell-1")
        self.assertTrue(terminal.process_active)

    def test_process_reconciliation_matches_expanded_shell_c_script(self) -> None:
        command = (
            'sh -c \'printf "codexdeck-live-probe-start\\n"; sleep 90; '
            'printf "codexdeck-live-probe-end\\n"\''
        )
        child_command = (
            '/sandbox -- /bin/bash -c sh -c printf "codexdeck-live-probe-start\\n"; '
            'sleep 90; printf "codexdeck-live-probe-end\\n"'
        )

        self.assertTrue(TerminalStore._command_matches_child(command, child_command))
        self.assertFalse(
            TerminalStore._command_matches_child(
                "sh -c 'printf other-probe; sleep 30'",
                child_command,
            )
        )

    def test_process_reconciliation_does_not_match_shared_runtime_tokens(self) -> None:
        store = TerminalStore()
        store.apply(
            "session",
            (
                TerminalUpdate(
                    "old-suite",
                    1.0,
                    process_id="cell-old",
                    command="python -m unittest discover -s tests -v",
                    status="running",
                    terminal_candidate=True,
                ),
            ),
        )
        child = ChildProcessActivity(
            ProcessIdentity(42, 7),
            command="python -m unittest tests.test_tui -q",
            state="S",
        )

        store.reconcile_children("session", (child,), 2.0)

        self.assertEqual(store.current_summaries("session"), [])

    def test_file_tail_descendant_merges_into_rollout_terminal(self) -> None:
        store = TerminalStore()
        store.apply(
            "session",
            (
                TerminalUpdate(
                    "rollout",
                    1.0,
                    call_id="call-watch",
                    process_id="cell-watch",
                    command="for module in tests; do run-test $module; done",
                    status="running",
                    capability=TerminalCapability.POLL_TRANSCRIPT,
                    terminal_candidate=True,
                ),
                TerminalUpdate(
                    "file",
                    2.0,
                    process_id="os:102:12",
                    command="run-test tests.test_tui",
                    status="running",
                    output="progress\n",
                    capability=TerminalCapability.FILE_TAIL,
                    terminal_candidate=True,
                    source="file-tail",
                ),
            ),
        )
        children = (
            ChildProcessActivity(
                ProcessIdentity(100, 10),
                command=(
                    "codex-linux-sandbox -- /bin/bash -c "
                    "for module in tests; do run-test $module; done"
                ),
                state="S",
            ),
            ChildProcessActivity(
                ProcessIdentity(101, 11),
                parent_pid=100,
                command="/bin/bash -c run-test tests.test_tui",
                state="S",
            ),
            ChildProcessActivity(
                ProcessIdentity(102, 12),
                parent_pid=101,
                command="run-test tests.test_tui",
                state="S",
            ),
        )

        self.assertTrue(store.reconcile_children("session", children, 3.0))

        terminals = store.current_summaries("session")
        self.assertEqual(len(terminals), 1)
        self.assertEqual(terminals[0].process_id, "cell-watch")
        self.assertEqual(terminals[0].capability, TerminalCapability.FILE_TAIL)
        self.assertEqual(terminals[0].chunks[0].text, "progress\n")

    def test_os_child_reopens_completed_nested_exec_without_protocol_process_id(self) -> None:
        store = TerminalStore()
        store.apply(
            "session",
            (
                TerminalUpdate(
                    "old-call",
                    0.5,
                    call_id="call-old",
                    command="git status --short",
                    status="completed",
                    terminal_candidate=True,
                ),
                TerminalUpdate(
                    "call",
                    1.0,
                    call_id="call-1",
                    command="printf ready; while :; do sleep 30; done",
                    status="running",
                    terminal_candidate=True,
                ),
                TerminalUpdate(
                    "outer-result",
                    2.0,
                    call_id="call-1",
                    status="completed",
                    output="ready\n",
                    capability=TerminalCapability.FINAL_TRANSCRIPT,
                    terminal_candidate=True,
                ),
            ),
        )
        child = ChildProcessActivity(
            ProcessIdentity(157982, 77),
            command=(
                "/usr/bin/codex-linux-sandbox -- /bin/bash -lc "
                "printf ready; while :; do sleep 30; done"
            ),
            state="S",
        )

        self.assertFalse(store.reconcile_children("session", (child,), 3.0))
        self.assertEqual(store.current_summaries("session"), [])
        self.assertTrue(store.reconcile_children("session", (child,), 4.0))

        terminal = store.current_summaries("session")[0]
        self.assertEqual(terminal.process_id, "os:157982:77")
        self.assertEqual(terminal.status, "running")
        self.assertTrue(terminal.process_active)
        self.assertEqual(terminal.chunks[0].text, "ready\n")
        old_terminal = next(
            item for item in store.summaries("session") if item.command == "git status --short"
        )
        self.assertEqual(old_terminal.status, "completed")
        self.assertFalse(old_terminal.process_active)

    def test_reconciliation_uses_one_process_tree_root_per_background_job(self) -> None:
        store = TerminalStore()
        command = "while :; do sleep 30; done"
        store.apply(
            "session",
            (
                TerminalUpdate(
                    "old-result",
                    1.0,
                    call_id="call-old",
                    command=command,
                    status="completed",
                    terminal_candidate=True,
                ),
                TerminalUpdate(
                    "new-result",
                    2.0,
                    call_id="call-new",
                    command=command,
                    status="completed",
                    terminal_candidate=True,
                ),
            ),
        )
        children = (
            ChildProcessActivity(
                ProcessIdentity(50, 5),
                parent_pid=10,
                command="codex-code-mode-host",
                state="S",
            ),
            ChildProcessActivity(
                ProcessIdentity(100, 10),
                parent_pid=50,
                command=f"codex-linux-sandbox -- /bin/bash -lc {command}",
                state="S",
            ),
            ChildProcessActivity(
                ProcessIdentity(101, 11),
                parent_pid=100,
                command=f"bwrap -- /bin/bash -lc {command}",
                state="S",
            ),
            ChildProcessActivity(
                ProcessIdentity(102, 12),
                parent_pid=101,
                command=f"/bin/bash -lc {command}",
                state="S",
            ),
        )

        store.reconcile_children("session", children, 3.0)
        self.assertEqual(store.current_summaries("session"), [])
        store.reconcile_children("session", children, 4.0)

        current = store.current_summaries("session")
        self.assertEqual(len(current), 1)
        self.assertEqual(current[0].root_call_id, "call-new")
        self.assertEqual(current[0].process_id, "os:100:10")

    def test_running_call_without_background_result_is_not_published(self) -> None:
        store = TerminalStore()
        store.apply(
            "session",
            (
                TerminalUpdate(
                    "call",
                    1.0,
                    call_id="call-foreground",
                    command="make test",
                    status="running",
                    terminal_candidate=True,
                ),
            ),
        )
        child = ChildProcessActivity(
            ProcessIdentity(42, 7),
            parent_pid=10,
            command="codex-linux-sandbox -- make test",
            state="S",
        )

        store.reconcile_children("session", (child,), 2.0)

        self.assertEqual(store.current_summaries("session"), [])
