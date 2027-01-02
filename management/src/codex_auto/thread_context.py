"""Keep execution evidence separate for each open main thread on a connection."""

from .execution_state import ExecutionState, selection
from .interrupted_tools import InterruptedTools


class ThreadContext(ExecutionState):
    def __init__(self):
        super().__init__()
        self.tools = InterruptedTools()
        self.running_turn = self.last_turn = self.user_interrupt = None
        self.gateway_blocked = False

    def restore(self, other):
        for key in ("permissions", "model", "effort", "tools", "running_turn", "last_turn",
                    "user_interrupt", "root_turn_id", "sleep_id", "gateway_blocked"):
            setattr(self, key, getattr(other, key))

    def park(self):
        saved = ThreadContext()
        saved.restore(self)
        if self.unverified_overrides():
            # In-flight acknowledgements are no longer owned by the foreground.
            saved.permissions = {**self.permissions, "approvalPolicy": None}
        return saved

    def turn_metadata(self, turn: dict, *, new: bool):
        super().turn_metadata(turn, new=new)
        if new:
            self.tools = InterruptedTools()
        items = turn.get("items")
        if isinstance(items, list):
            for item in items:
                self.tools.item(item)

    def background(self, message):
        """No quota decisions, progress credits or focus changes from inactive threads."""
        method = message["method"]
        params = message["params"]
        if method == "thread/settings/updated" and isinstance(params.get("threadSettings"), dict):
            self.observe_settings(params["threadSettings"])
        self.tools.observe(method, params, message.get("id"), self.running_turn)
        if self.running_turn and params.get("turnId") == self.running_turn:
            self.sleep_event(method, params.get("item"))
        turn = params.get("turn")
        if not isinstance(turn, dict) or not isinstance(turn.get("id"), str):
            return
        if method == "turn/started":
            self.turn_metadata(turn, new=turn["id"] != self.last_turn)
            self.running_turn = self.last_turn = turn["id"]
        elif method == "turn/completed" and turn["id"] == self.running_turn:
            self.turn_metadata(turn, new=False)
            self.running_turn = None

    def opened(self, result):
        self.observe_permissions(result, snapshot=True)
        self.settings(selection(result, "reasoningEffort"))
        turns = result["thread"].get("turns")
        if isinstance(turns, list):
            for turn in reversed(turns):
                if (isinstance(turn, dict) and turn.get("status") == "inProgress"
                        and isinstance(turn.get("id"), str)):
                    self.turn_metadata(turn, new=turn["id"] != self.last_turn)
                    self.running_turn = self.last_turn = turn["id"]
                    break
