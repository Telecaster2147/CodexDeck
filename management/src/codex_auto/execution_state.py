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

    def remember_overrides(self, request_id, params):
        fields = permission_fields({k: v for k, v in params.items() if v is not None})
        if params.get("cwd") is not None:
            fields["cwd"] = params["cwd"]
        if fields:
            self.pending[request_id]["permissions"] = fields

    def observe_settings(self, settings):
        self.observe_permissions(settings)
        changed = permission_fields(settings).keys() | (settings.keys() & {"cwd"})
        # A partial notification supersedes only the fields it actually reports.
        overrides = {}
        for key, request in self.pending.items():
            fields = request.get("permissions", {})
            remaining = {k: v for k, v in fields.items() if k not in changed}
            if remaining:
                overrides[key] = {"permissions": remaining}
        self.settings(selection(settings))
        self.pending.update(overrides)

    def unverified_overrides(self):
        return any(
            key not in self.permissions or self.permissions[key] != value
            for request in self.pending.values()
            for key, value in request.get("permissions", {}).items()
        )

    def observe_permissions(self, settings, *, snapshot=False):
        if snapshot:
            self.permissions.clear()
        self.permissions.update(permission_fields(settings))
        if "cwd" in settings:
            self.permissions["cwd"] = settings["cwd"]


def permission_fields(settings):
    fields = {key: settings[key] for key in (
        "approvalPolicy", "approvalsReviewer", "sandbox", "activePermissionProfile",
    ) if key in settings}
    # Resume responses use sandbox, settings notifications use sandboxPolicy.
    if "sandboxPolicy" in settings:
        value = settings["sandboxPolicy"]
        fields["sandbox"] = value if fields.get("sandbox", value) == value else None
    return fields


def valid_permissions(fields):
    if fields.get("approvalsReviewer", "user") not in ("user", "auto_review", "guardian_subagent"):
        return False
    policy = fields.get("approvalPolicy", "on-request")
    if isinstance(policy, dict):
        granular = policy.get("granular")
        if (set(policy) != {"granular"} or not isinstance(granular, dict)
                or not {"rules", "sandbox_approval", "mcp_elicitations"} <= granular.keys()
                or not all(type(v) is bool for v in granular.values())):
            return False
    elif policy not in ("untrusted", "on-request", "never", "on-failure"):
        return False
    if "sandbox" in fields:
        sandbox = fields["sandbox"]
        if not isinstance(sandbox, dict) or sandbox.get("type") not in (
            "readOnly", "workspaceWrite", "externalSandbox", "dangerFullAccess",
        ):
            return False
    profile = fields.get("activePermissionProfile")
    return profile is None or (
        isinstance(profile, dict) and isinstance(profile.get("id"), str) and bool(profile["id"])
    )
