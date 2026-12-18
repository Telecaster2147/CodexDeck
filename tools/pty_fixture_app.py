#!/usr/bin/env python3
"""Deterministic synthetic TUI used by the real-PTY verification tool."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import replace
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from textual.widgets import Input, ListView, RichLog, Tabs  # noqa: E402

from codexdeck.codex.thread_relations import ThreadRelation  # noqa: E402
from codexdeck.models import (  # noqa: E402
    AttentionRequest,
    AttentionState,
    CodexPaths,
    InstanceSnapshot,
    MonitorSnapshot,
    NetworkEvidence,
    NormalizedEvent,
    ProcessIdentity,
    ProcessInfo,
    SessionHealth,
    TerminalCapability,
    TerminalChunk,
    TerminalSessionSummary,
)
from codexdeck.preferences import CodexDeckPreferences  # noqa: E402
from codexdeck.presentation.tui.navigation import NavigationItem  # noqa: E402
from codexdeck.presentation.tui.terminal_panel import TerminalPanel  # noqa: E402
from codexdeck.presentation.tui.textual_app import CodexDeckApp  # noqa: E402
from codexdeck.state_machine import SessionStateMachine  # noqa: E402


class FixtureApp(CodexDeckApp):
    def _poll_live_events(self) -> None:
        super()._poll_live_events()
        state_path = os.environ.get("CODEXDECK_PTY_STATE")
        if not state_path or self.rebuilding:
            return
        panel = self.query_one(TerminalPanel)
        terminal = panel._terminals.get(panel._selected_terminal_id)
        log = self.query_one("#terminal-output", RichLog)
        sessions = {session.session_id: session for session in self.snapshot.sessions}
        selected = self.selected_session
        state = {
            "focus": self.focused.id if self.focused else None,
            "selected_session": selected.session_id if selected else None,
            "selected_terminal": terminal.terminal_id if terminal else None,
            "process_id": terminal.process_id if terminal else None,
            "workspace": terminal.cwd if terminal else None,
            "visible_tab": self.query_one("#detail-tabs", Tabs).active,
            "terminal_visible": log.is_on_screen,
            "scroll_y": log.scroll_y,
            "max_scroll_y": log.max_scroll_y,
            "follow": self.follow,
            "search_visible": self.query_one("#terminal-search", Input).is_on_screen,
            "search_query": panel._search_query,
            "matches": len(panel._match_rows),
            "row_count": sum(item.kind == "session" for item in
                             self.query_one("#session-list", ListView).children
                             if isinstance(item, NavigationItem)),
            "active_lifecycle": sessions["SESSION_ACTIVE"].lifecycle.name,
            "retained_lifecycle": sessions["SESSION_RETAINED"].lifecycle.name,
            "exit_retained": sessions["SESSION_RETAINED"].process_exited,
            "size": [self.size.width, self.size.height],
            "refresh_completed_at": self.sampling_coordinator.completed_at,
            "full_refreshes": self.engine.full_refreshes,
        }
        with open(state_path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(state) + "\n")



class FixtureEngine:
    interval = 2.0
    full_refreshes = 0

    def baseline(self) -> None:
        return None

    def prepare_initial_snapshot(self) -> MonitorSnapshot:
        return fixture_snapshot()

    def sample(self) -> MonitorSnapshot:
        self.full_refreshes += 1
        return fixture_snapshot()

    def refresh_events(self, snapshot: MonitorSnapshot) -> MonitorSnapshot:
        return snapshot

    def pin_session(self, session: SessionHealth | None) -> None:
        return None


def _process(pid: int, session_id: str, title: str, workspace: str) -> ProcessInfo:
    return ProcessInfo(
        ProcessIdentity(pid, 100 + pid),
        1,
        "codex",
        10,
        0.0,
        "S",
        "futex",
        "codex",
        "session",
        instance_id="INSTANCE_A",
        session_id=session_id,
        session_title=title,
        cwd=workspace,
    )


def fixture_snapshot() -> MonitorSnapshot:
    machine = SessionStateMachine(900)
    active_process = _process(4101, "SESSION_ACTIVE", "PTY Fixture Active", "/workspace-a")
    retained_process = _process(4102, "SESSION_RETAINED", "PTY Fixture Retained", "/workspace-b")
    machine.ingest(
        "INSTANCE_A:SESSION_ACTIVE",
        [
            NormalizedEvent(10.0, "TURN_STARTED", "turn started", source_id="active-start"),
            NormalizedEvent(11.0, "TOOL_RUNNING", "exec running", source_id="active-tool"),
        ],
    )
    machine.ingest(
        "INSTANCE_A:SESSION_RETAINED",
        [
            NormalizedEvent(8.0, "TURN_STARTED", "turn started", source_id="retained-start"),
            NormalizedEvent(9.0, "TURN_COMPLETED", "turn completed", source_id="retained-done"),
        ],
    )
    active = machine.derive(
        "INSTANCE_A:SESSION_ACTIVE", active_process, NetworkEvidence(), 12.0
    )
    retained = machine.derive(
        "INSTANCE_A:SESSION_RETAINED", retained_process, NetworkEvidence(), 12.0
    )
    retained.process_exited = True
    active.terminal_sessions = [
        TerminalSessionSummary(
            "TERMINAL_ACTIVE",
            process_id="PROCESS_4101",
            command="printf PTY_FIXTURE_OUTPUT",
            cwd="/workspace-a",
            status="running",
            process_active=True,
            capability=TerminalCapability.POLL_TRANSCRIPT,
            chunks=(
                TerminalChunk(
                    "PTY_CHUNK_1",
                    11.0,
                    stream="stdout",
                    text="".join(f"synthetic line {index}\n" for index in range(10))
                    + "PTY_FIXTURE_OUTPUT\n"
                    + "".join(f"synthetic line {index}\n" for index in range(30))
                    + "PTY_FIXTURE_OUTPUT\n",
                    sequence=1,
                ),
            ),
        )
    ]
    active.terminal_sessions.append(replace(
        active.terminal_sessions[0],
        terminal_id="TERMINAL_SECONDARY",
        process_id="PROCESS_4106",
        command="printf PTY_SECONDARY_OUTPUT",
        chunks=(),
    ))
    home = Path("/tmp/CODEX_HOME_A")
    paths = CodexPaths(
        home,
        home,
        home / "state_5.sqlite",
        home / "logs_2.sqlite",
        home / "session_index.jsonl",
        home / "sessions",
    )
    instance = InstanceSnapshot(
        "INSTANCE_A",
        paths,
        "CODEX_HOME_A",
        "CODEX_HOME_A",
        "fixture",
        processes=[active_process, retained_process],
        sessions=[active, retained],
    )
    if os.environ.get("CODEXDECK_PTY_THREAD_HIERARCHY") == "1":
        for pid, key, title, parent, kind in (
            (4103, "SESSION_AGENT", "PTY Child Agent", "SESSION_ACTIVE", "subagent"),
            (4104, "SESSION_SIDE", "PTY Hidden Sidechat", "SESSION_ACTIVE", "sidechat"),
            (4105, "SESSION_SIDE_CHILD", "PTY Hidden Side Agent", "SESSION_SIDE", "subagent"),
        ):
            process = _process(pid, key, title, "/workspace-child")
            process.thread_relation = ThreadRelation(parent_id=parent, kind=kind)
            session = machine.derive(f"INSTANCE_A:{key}", process, NetworkEvidence(), 12.0)
            session.attention = AttentionState.APPROVAL
            session.attention_request = AttentionRequest(
                AttentionState.APPROVAL, summary="PTY_AGENT_APPROVAL",
            )
            if key == "SESSION_AGENT":
                terminal = active.terminal_sessions[0]
                session.terminal_sessions = [replace(
                    terminal,
                    terminal_id="TERMINAL_AGENT",
                    process_id="PROCESS_4103",
                    cwd=process.cwd,
                    command="printf PTY_AGENT_OUTPUT",
                    chunks=(replace(terminal.chunks[0], text=terminal.chunks[0].text.replace("PTY_FIXTURE_OUTPUT", "PTY_AGENT_OUTPUT")),),
                )]
            instance.sessions.append(session)
            instance.processes.append(process)
    return MonitorSnapshot("2026-07-24T12:00:00+08:00", 2.0, [instance])


def main() -> int:
    preferences = CodexDeckPreferences(
        show_hidden_sessions=True,
        follow_output=True,
    )
    app = FixtureApp(
        FixtureEngine(),
        fixture_snapshot(),
        sampling=True,
        preferences=preferences,
    )
    app.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
