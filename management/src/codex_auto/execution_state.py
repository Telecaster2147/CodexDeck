"""Retain only execution metadata needed when a native turn loses quota."""


def selection(params: dict, effort_key: str = "effort") -> dict:
    mode = params.get("collaborationMode")
    settings = mode.get("settings") if isinstance(mode, dict) else None
    if isinstance(settings, dict):
        params = settings
        effort_key = "reasoning_effort" if "reasoning_effort" in params else "reasoningEffort"
    elif effort_key == "effort" and effort_key not in params:
        effort_key = "reasoningEffort" if "reasoningEffort" in params else "reasoning_effort"
    selected = {}
    model = params.get("model")
    if isinstance(model, str) and model:
        selected["model"] = model
    if effort_key in params:
        effort = params[effort_key]
        if effort is None or isinstance(effort, str):
            selected["effort"] = effort or None
    return selected


class ExecutionState:
    def __init__(self):
        self.model = self.effort = None
        self.permissions = {}
        self.root_turn_id = self.sleep_id = None
        self.pending: dict[int | str, dict] = {}
        self.daemon_turn: str | None = None
        self.live_turn: str | None = None
        self.progressed = False

    @property
    def sleeping(self):
        return self.sleep_id is not None

    def settings(self, selected: dict, request_id=None):
        self.model = selected.get("model", self.model)
        self.effort = selected.get("effort", self.effort)
        # A newer accepted selection supersedes older replies still in flight.
        for key in list(self.pending):
            del self.pending[key]
            if key == request_id:
                break

    def turn_metadata(self, turn: dict, *, new: bool):
        if new:
            self.root_turn_id = self.sleep_id = self.daemon_turn = None
        root = turn.get("rootTurnId")
        if isinstance(root, str) and root:
            self.root_turn_id = root
        if turn.get("turnTrigger") == "daemon_recovery":
            self.daemon_turn = turn["id"]

    def sleep_event(self, method: str, item: object):
        if not isinstance(item, dict) or item.get("type") != "sleep":
            return
        key = item.get("id")
        if isinstance(key, str) and key:
            if method == "item/started":
                self.sleep_id = key
            elif method == "item/completed" and self.sleep_id == key:
                self.sleep_id = None

    def observe_permissions(self, settings):
        for key in ("approvalPolicy", "sandbox", "activePermissionProfile"):
            if settings.get(key) is not None:
                self.permissions[key] = settings[key]
