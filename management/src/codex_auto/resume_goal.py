"""Goal handoff and continuation after reconnect."""

from __future__ import annotations

from collections.abc import Callable
from uuid import uuid4


class ResumeGoal:
    """Resume a quota-limited Goal or continue a confirmed interrupted turn."""

    def __init__(self, thread_id: str | None, interrupted_turn: str | None = None):
        self.thread_id = thread_id
        self.interrupted_turn = interrupted_turn
        self.pause_check: Callable[[], bool] | None = None
        self.pending_pause: dict | None = None
        self.resume_id: int | str | None = None
        self.lookup_id: int | str | None = None
        self.resumed = False
        self.rejected = False
        self.idle = False
        self.reconnect_id = f"codex-auto-reconnect-{uuid4()}"
        self.request_id = f"codex-auto-goal-{uuid4()}"
        self.history_id = f"codex-auto-history-{uuid4()}"
        self.continue_id = f"codex-auto-continue-{uuid4()}"
        self.original: dict | None = None
        self.reminder_id = f"codex-auto-subagent-reminder-{uuid4()}"
        self.reminder_thread: str | None = None
        self.reminder_turn: str | None = None
        self.handoff_summary = ""
        self.continuation_accepted = False
        self.expected_continue_turn: str | None = None

    def _activate(self, thread_id: str, message: dict):
        self.thread_id = None
        self.original = message
        self.reminder_thread = thread_id
        return None, {
            "id": self.request_id,
            "method": "thread/goal/set",
            "params": {"threadId": thread_id, "status": "active"},
        }

    def subagent_reminder(self) -> dict | None:
        if not (self.continuation_accepted and self.reminder_thread and self.reminder_turn):
            return None
        thread_id, self.reminder_thread = self.reminder_thread, None
        if not self.handoff_summary:
            return None
        return {
            "id": self.reminder_id,
            "method": "turn/steer",
            "params": {
                "threadId": thread_id,
                "expectedTurnId": self.reminder_turn,
                "input": [{
                    "type": "text",
                    "text": self.handoff_summary,
                }],
            },
        }

    def client(self, message: dict) -> None:
        params = message.get("params")
        method = message.get("method")
        if self.reminder_thread is not None and method in {
            "thread/start", "thread/resume", "thread/fork",
            "thread/goal/set", "thread/goal/clear", "turn/start", "turn/steer", "turn/interrupt",
        }:
            if method in {"thread/start", "thread/resume", "thread/fork"} or (
                isinstance(params, dict) and params.get("threadId") == self.reminder_thread
            ):
                self.reminder_thread = None
        if self.thread_id is None or not isinstance(params, dict):
            return
        if params.get("threadId") != self.thread_id:
            if method in {"thread/start", "thread/resume", "thread/fork"} and self.resumed:
                self.thread_id = None
            return
        if method == "thread/resume" and not self.resumed:
            self.resume_id = message.get("id")
            self.rejected = False
        elif method == "thread/goal/get" and self.resumed and self.lookup_id is None:
            self.lookup_id = message.get("id")
        elif method in {
            "thread/goal/set",
            "thread/goal/clear",
            "turn/start",
            "turn/steer",
            "turn/interrupt",
        }:
            self.thread_id = None

    def reconnect_lookup(self, active: str | None) -> dict | None:
        """A transport reconnect may omit the usual startup Goal read."""
        if (not self.thread_id or active != self.thread_id or not self.resumed
                or not self.idle or self.lookup_id is not None or self.pending_pause):
            return None
        self.lookup_id = self.reconnect_id
        return {"id": self.reconnect_id, "method": "thread/goal/get",
                "params": {"threadId": active}}
