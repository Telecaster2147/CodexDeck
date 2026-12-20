"""Goal handoff and continuation after reconnect."""

from __future__ import annotations

from collections.abc import Callable
from uuid import uuid4

from .recovery_receipts import claim, record
from .resume_coordinator import ResumeCoordinator


class ResumeGoal:
    """Resume a quota-limited Goal or continue a confirmed interrupted turn."""

    def __init__(self, thread_id: str | None, interrupted_turn: str | None = None):
        self.automatic = False
        self.coordinator: ResumeCoordinator | None = None
        self.thread_id = thread_id
        self.interrupted_turn = interrupted_turn
        self.pause_check: Callable[[], bool] | None = None
        self.pending_pause: dict | None = None
        self.checking_history = False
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
            "thread/settings/update",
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

    def server(self, message: dict) -> tuple[dict | None, dict | None]:
        result = self._receive(message)
        gate = self.coordinator
        if gate and gate.claimed:
            if self.continuation_accepted and self.reminder_turn and (
                self.expected_continue_turn in (None, self.reminder_turn)
            ):
                record(gate.thread, "accepted")
                gate.claimed = False
                gate.refused = True
            elif message.get("id") in (self.request_id, self.continue_id) and not self.continuation_accepted:
                record(gate.thread, "uncertain")
        return result

    def _receive(self, message):
        response_id = message.get("id")
        gate = self.coordinator
        if gate:
            gate.observe(message)
            if response_id is not None and response_id == self.resume_id:
                result = message.get("result")
                if not isinstance(result, dict) or not gate.confirm(result):
                    self.rejected = True
                    self.thread_id = None
                    return message, None
        if response_id == self.reminder_id:
            return None, None
        if response_id == self.continue_id:
            result = message.get("result")
            turn = result.get("turn") if isinstance(result, dict) else None
            turn_id = turn.get("id") if isinstance(turn, dict) else None
            if not isinstance(turn_id, str) or self.reminder_turn not in (None, turn_id):
                self.reminder_thread = None
            else:
                self.continuation_accepted = True
                self.expected_continue_turn = turn_id
            return None, self.subagent_reminder()
        if response_id == self.request_id and self.original is not None:
            original, self.original = self.original, None
            result = message.get("result")
            goal = result.get("goal") if isinstance(result, dict) else None
            if (
                isinstance(goal, dict)
                and goal.get("threadId") == original["result"]["goal"]["threadId"]
                and goal.get("status") == "active"
            ):
                self.continuation_accepted = True
                return (
                    {**original, "result": {**original["result"], "goal": goal}},
                    self.subagent_reminder(),
                )
            self.reminder_thread = None
            return original, None
        if response_id == self.history_id:
            self.checking_history = False
            paused, self.pending_pause = self.pending_pause, None
            thread_id, self.thread_id = self.thread_id, None
            result = message.get("result")
            turns = result.get("data") if isinstance(result, dict) else None
            latest = turns[0] if isinstance(turns, list) and turns else None
            if (
                thread_id is not None
                and self.idle
                and isinstance(latest, dict)
                and latest.get("id") == self.interrupted_turn
                and latest.get("status") in {"failed", "interrupted", "completed"}
            ):
                if paused is not None and paused["result"]["goal"]["status"] != "usageLimited":
                    if not (self.pause_check and self.pause_check()):
                        return paused, None
                if gate and not gate.authorize(latest):
                    return paused, None
                if self.automatic and not gate and not claim(thread_id, self.interrupted_turn):
                    record(thread_id, "manual")
                    return paused, None
                if paused is not None:
                    return self._activate(thread_id, paused)
                self.reminder_thread = thread_id
                start = {
                    "id": self.continue_id,
                    "method": "turn/start",
                    "params": {
                        "threadId": thread_id,
                        "input": [{"type": "text", "text": "continue"}],
                    },
                }
                if gate:
                    gate.continuation(start["params"])
                return None, start
            return paused, None
        params = message.get("params")
        if (
            self.reminder_thread is not None
            and isinstance(params, dict)
            and params.get("threadId") == self.reminder_thread
        ):
            turn = params.get("turn")
            turn_id = turn.get("id") if isinstance(turn, dict) else None
            if isinstance(turn_id, str) and self.expected_continue_turn in (None, turn_id):
                if message.get("method") == "turn/started":
                    self.reminder_turn = turn_id
                    return message, self.subagent_reminder()
                if message.get("method") == "turn/completed" and self.reminder_turn == turn_id:
                    self.reminder_thread = None
        if (
            self.resumed
            and self.thread_id is not None
            and isinstance(params, dict)
            and params.get("threadId") == self.thread_id
        ):
            status = params.get("status")
            if self.checking_history and message.get("method") in {
                "thread/goal/updated", "thread/goal/cleared",
            }:
                # A different window can supersede the Goal lookup before the
                # last-turn reply. Only an identical snapshot is still safe.
                original = self.pending_pause and self.pending_pause["result"]["goal"]
                if not original or params.get("goal") != original or message["method"] == "thread/goal/cleared":
                    self.thread_id = None
            if message.get("method") == "turn/started" or (
                message.get("method") == "thread/status/changed"
                and isinstance(status, dict)
                and status.get("type") == "active"
            ):
                self.thread_id = None
        if self.thread_id is None or response_id is None:
            return message, None
        result = message.get("result")
        if response_id == self.resume_id:
            self.resume_id = None
            thread = result.get("thread") if isinstance(result, dict) else None
            self.resumed = isinstance(thread, dict) and thread.get("id") == self.thread_id
            self.rejected = not self.resumed
            status = thread.get("status") if self.resumed else None
            self.idle = isinstance(status, dict) and status.get("type") == "idle"
        if not isinstance(result, dict):
            return message, None
        if response_id != self.lookup_id:
            return message, None
        goal = result.get("goal")
        thread_id = self.thread_id
        if isinstance(goal, dict) and goal.get("threadId") == thread_id:
            if gate:
                gate.goal_seen = True
            if (gate or self.automatic) and goal.get("status") == "complete":
                self.thread_id = None
                return message, None
            if goal.get("status") == "usageLimited":
                if not gate and not self.automatic:
                    return self._activate(thread_id, message)
                if self.idle and self.interrupted_turn:
                    self.pending_pause = message
            if goal.get("status") == "paused" and self.pause_check and self.pause_check():
                self.pending_pause = message
        if (
            self.interrupted_turn
            and self.idle
            and (
                self.pending_pause is not None
                or ("goal" in result and goal is None)
                or (
                    isinstance(goal, dict)
                    and goal.get("threadId") == thread_id
                    and goal.get("status") == "complete"
                )
            )
        ):
            self.lookup_id = None
            self.checking_history = True
            return None if self.pending_pause else message, {
                "id": self.history_id,
                "method": "thread/turns/list",
                "params": {"threadId": thread_id, "limit": 1, "sortDirection": "desc"},
            }
        self.thread_id = None
        return message, None
