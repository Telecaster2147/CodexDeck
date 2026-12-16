"""Bounded identity evidence for one native window."""
from collections import OrderedDict
from threading import Lock


class ChildActivity:
    """Retain bounded IDs only, never prompts, results, or agent messages."""

    LIMIT = 256

    def __init__(self) -> None:
        self._lock = Lock()
        self._turns: OrderedDict[tuple[str, str], bool] = OrderedDict()
        self._current: OrderedDict[str, str] = OrderedDict()
        self._parents: OrderedDict[str, str] = OrderedDict()
        self._waits: OrderedDict[tuple[str, str], frozenset[tuple[str, str]]] = OrderedDict()
        self._delivered: OrderedDict[tuple[str, str], bool] = OrderedDict()

    @staticmethod
    def _id(value: object) -> bool:
        return isinstance(value, str) and 0 < len(value) <= 256

    def _put(self, mapping: OrderedDict, key: object, value: object) -> None:
        mapping[key] = value
        mapping.move_to_end(key)
        while len(mapping) > self.LIMIT:
            mapping.popitem(last=False)

    def start_main_turn(self) -> None:
        """A completed turn from an earlier parent task is no longer a handoff candidate."""
        with self._lock:
            for pair in list(self._turns):
                if self._turns[pair]:
                    self._turns.pop(pair)
            self._delivered.clear()
            self._waits.clear()

    def observe(self, message: dict) -> None:
        with self._lock:
            self._observe(message)

    def _observe(self, message: dict) -> None:
        params = message.get("params")
        if not isinstance(params, dict):
            return
        method, thread = message.get("method"), params.get("threadId")
        if not self._id(thread):
            return
        if method in ("turn/started", "turn/completed"):
            turn = params.get("turn")
            turn_id = turn.get("id") if isinstance(turn, dict) else None
            if not self._id(turn_id):
                return
            if method == "turn/started":
                last = self._current.get(thread)
                if last != turn_id:
                    self._turns.pop((thread, last), None)
            self._put(self._turns, (thread, turn_id), method == "turn/completed")
            if method == "turn/started" or thread not in self._current:
                self._put(self._current, thread, turn_id)
            return
        item = params.get("item")
        if method not in ("item/started", "item/completed") or not isinstance(item, dict):
            return
        if item.get("type") != "collabAgentToolCall" or item.get("senderThreadId") != thread:
            return
        receivers = item.get("receiverThreadIds")
        if not isinstance(receivers, list) or len(receivers) > self.LIMIT:
            return
        children = [child for child in receivers if self._id(child) and child != thread]
        tool, status = item.get("tool"), item.get("status")
        if tool == "spawnAgent" and method == "item/completed" and status == "completed":
            for child in children:
                self._put(self._parents, child, thread)
        call = item.get("id")
        if tool not in ("wait", "waitAgent") or not self._id(call):
            return
        key = (thread, call)
        if method == "item/started":
            pairs = frozenset((child, self._current[child]) for child in children
                              if self._parents.get(child) == thread and child in self._current)
            self._put(self._waits, key, pairs)
            return
        pairs = self._waits.pop(key, frozenset())
        states = item.get("agentsStates")
        if status != "completed" or not isinstance(states, dict):
            return
        for child, turn_id in pairs:
            state = states.get(child)
            if (child in children and self._parents.get(child) == thread
                    and self._current.get(child) == turn_id
                    and self._turns.get((child, turn_id)) is True
                    and isinstance(state, dict) and state.get("status") == "completed"):
                self._put(self._delivered, (child, turn_id), True)

    def snapshot(self) -> tuple[frozenset[tuple[str, str]], frozenset[tuple[str, str]]]:
        with self._lock:
            observed = frozenset(self._turns)
            return observed, frozenset(self._delivered).intersection(observed)
