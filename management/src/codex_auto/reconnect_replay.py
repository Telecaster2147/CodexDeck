"""Keep Tab input in the native TUI while the interrupted turn is recovered."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .local_server import ResumeGoal


class ReconnectReplay:
    """One connection, one interrupted thread. All methods run under the bridge lock."""

    def __init__(self, goal: ResumeGoal):
        self.goal = goal
        self.thread = goal.thread_id
        self.held: dict | None = None
        self.cursor: str | None = None
        self.started: dict | None = None
        self.waiting_for: str | None = None

    def begin(self, response: dict, active: str | None) -> dict | None:
        lookup = self.goal.reconnect_lookup(active)
        if lookup:
            self.held = response
            self.waiting_for = lookup["id"]
        return lookup

    def fail(self) -> dict | None:
        if self.held is None:
            return None
        response, self.held = self.held, None
        self.goal.thread_id = None
        self.goal.reminder_thread = None
        self.goal.pending_pause = None
        if self.goal.coordinator:
            from .recovery_receipts import record

            record(self.thread, "uncertain")
            self.goal.coordinator.refused = True
        self.waiting_for = None
        # Native reconnect treats -32600 as unavailable (retains input).
        # A transient error retries against an idle backend and drains Tab.
        return {"id": response["id"], "error": {
            "code": -32600, "message": "Could not confirm continuation. Check the thread before resuming.",
        }}

    def observe(self, message: dict, request: dict | None) -> dict | None:
        if self.held is None:
            return None
        goal = self.goal
        params = message.get("params")
        if isinstance(params, dict) and params.get("threadId") == self.thread:
            turn = params.get("turn")
            if message.get("method") == "turn/started" and isinstance(turn, dict):
                if isinstance(turn.get("id"), str) and turn["id"]:
                    self.started = turn
            if message.get("method") == "turn/completed" and self.started and isinstance(turn, dict):
                if turn.get("id") == self.started["id"]:
                    return self._release(completed=True)

        if self.waiting_for is not None and message.get("id") == self.waiting_for:
            result = message.get("result")
            if not isinstance(result, dict):
                return self.fail()
            if self.waiting_for in (goal.continue_id, goal.request_id):
                if not goal.continuation_accepted:
                    return self.fail()
                self.waiting_for = None
            elif request:
                self.waiting_for = request["id"]
                return None
            else:
                if self.waiting_for == goal.reconnect_id:
                    value = result.get("goal")
                    if "goal" not in result or (value is not None and (
                        not isinstance(value, dict) or value.get("threadId") != self.thread
                    )):
                        return self.fail()
                if self.waiting_for == goal.history_id:
                    data = result.get("data")
                    if not isinstance(data, list) or not data or not isinstance(data[0], dict):
                        return self.fail()
                if goal.coordinator and goal.coordinator.refused and not self.started:
                    return self.fail()
                # An intentional pause, newer turn or other ineligible state.
                return self._release()

        if self.started and self.waiting_for is None:
            if goal.expected_continue_turn not in (None, self.started["id"]):
                return self.fail()
            return self._release()
        return None

    def _release(self, *, completed: bool = False) -> dict:
        response, self.held = self.held, None
        assert response is not None
        self.waiting_for = None
        if self.started:
            result = response["result"]
            if not completed:
                result["thread"]["status"] = {"type": "active", "activeFlags": []}
            cursor = result.get("turnsBackwardsCursor")
            if isinstance(cursor, str) and cursor:
                self.cursor = cursor
        return response

    def refresh_page(self, message: dict) -> bool:
        """Only the first backwards page anchored before our turn is stale."""
        if not self.cursor:
            return False
        params = message.get("params")
        if not isinstance(params, dict) or params.get("threadId") != self.thread:
            return False
        method = message.get("method")
        if method == "thread/resume":
            self.cursor = None
        if method != "thread/turns/list" or params.get("sortDirection") != "desc":
            return False
        cursor, self.cursor = self.cursor, None
        if params.get("cursor") != cursor:
            return False
        del params["cursor"]
        return True
