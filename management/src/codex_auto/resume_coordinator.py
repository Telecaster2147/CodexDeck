"""Verify actual resume settings and serialize automatic quota continuation."""

from __future__ import annotations

from pathlib import Path

from .execution_state import permission_fields, selection, valid_permissions
from .recovery_receipts import claim, record

PROMPT = ("Continue the interrupted task from the saved conversation. "
          "Check current state before repeating any actions.")


def _default_workspace(sandbox):
    flags = ("networkAccess", "excludeSlashTmp", "excludeTmpdirEnvVar")
    return (isinstance(sandbox, dict)
            and sandbox.keys() == {"type", "writableRoots", *flags}
            and sandbox["type"] == "workspaceWrite" and sandbox["writableRoots"] == []
            and all(sandbox[key] is False for key in flags))


class ResumeCoordinator:
    def __init__(self, thread, turn, model, policy, *, sleeping=False, root=None,
                 cwd=None, permissions=None, ordinary=False):
        self.ordinary = ordinary
        self.legacy_workspace = False
        self.thread = thread
        self.turn = turn
        self.model = model
        self.policy = policy
        self.sleeping = sleeping
        self.root = root
        self.cwd = cwd
        self.permissions = dict(permissions or {})
        self.source_cwd = self.permissions.pop("cwd", str(cwd))
        self.readback = {}
        self.verified = False
        self.refused = False
        self.claimed = False
        self.persistent = False
        self.confirmed_mode = None
        self.goal_seen = False

    def reconnect_client(self, params):
        info = params.get("clientInfo") if isinstance(params, dict) else None
        self.legacy_workspace = bool(
            self.ordinary and isinstance(info, dict) and info.get("name") == "codex-tui"
            and info.get("version") == "0.177.4"
        )

    def _permissions_match(self):
        expected = self.permissions
        if not valid_permissions(expected) or not valid_permissions(self.readback):
            return False
        # The 0.177.4 TUI can report a null profile on start and the built-in
        # workspace profile on reconnect. Limit this to the observed defaults.
        if (self.legacy_workspace and expected.get("activePermissionProfile", "") is None
                and self.readback.get("activePermissionProfile") == {"id": ":workspace", "extends": None}
                and expected.get("approvalPolicy") == "on-request"
                and expected.get("approvalsReviewer") == "user"
                and _default_workspace(expected.get("sandbox"))
                and _default_workspace(self.readback.get("sandbox"))):
            expected = {**expected, "activePermissionProfile": self.readback["activePermissionProfile"]}
        return all(key in self.readback and self.readback[key] == value for key, value in expected.items())

    def _cwd_matches(self, cwd):
        return self.cwd is None or (isinstance(cwd, str) and Path(cwd) == self.cwd)

    def confirm(self, result):
        self.verified = False
        self.confirmed_mode = None
        thread = result.get("thread")
        if not isinstance(thread, dict) or thread.get("id") != self.thread:
            return False
        status = thread.get("status")
        if isinstance(status, dict) and status.get("type") == "active":
            self.refused = True
            record(self.thread, "native")
            return True
        self.readback = permission_fields(result)
        if (not self._cwd_matches(self.source_cwd)
                or not self._cwd_matches(result.get("cwd", thread.get("cwd")))
                or ("cwd" in thread and not self._cwd_matches(thread["cwd"]))
                or not self._permissions_match()):
            record(self.thread, "manual" if self.ordinary else "unverified")
            return False
        if self.ordinary:
            self.verified = True
            return True
        model, effort = result.get("model"), result.get("reasoningEffort")
        self.persistent = bool(model) and model == self.model and effort == "persistent"
        self.verified = self.persistent or (
            self.policy.allow_downgrade and isinstance(model, str) and bool(model)
            and isinstance(effort, str)
            and effort in {"none", "minimal", "low", "medium", "high", "xhigh", "max"}
        )
        if self.verified:
            self.confirmed_mode = (model, effort)
        record(self.thread, "verified" if self.persistent else
               "fallback" if self.verified else "unverified")
        return self.verified

    def observe(self, message):
        if self.refused:
            return
        params = message.get("params")
        if not isinstance(params, dict) or params.get("threadId") != self.thread:
            return
        method = message.get("method")
        if method == "thread/settings/updated":
            settings = params.get("threadSettings")
            effective = selection(settings) if isinstance(settings, dict) else {}
            fields = permission_fields(settings) if isinstance(settings, dict) else {}
            expected = self.readback if self.verified else self.permissions
            if (not isinstance(settings, dict) or not valid_permissions(fields)
                    or ("cwd" in settings and not self._cwd_matches(settings["cwd"]))
                    or any(key in expected and expected[key] != value for key, value in fields.items())):
                self.refused = True
            elif self.verified:
                self.readback.update(fields)
            if self.confirmed_mode and (
                effective.get("model", self.confirmed_mode[0]) != self.confirmed_mode[0]
                or effective.get("effort", self.confirmed_mode[1]) != self.confirmed_mode[1]
            ):
                self.verified = False
                record(self.thread, "unverified")
        if not self.claimed and method == "thread/goal/updated":
            goal = params.get("goal")
            self.goal_seen = self.goal_seen or isinstance(goal, dict)
            if isinstance(goal, dict) and goal.get("status") in {"active", "blocked"}:
                self.refused = True
        # A resume with no Goal sends an initial cleared notification. Explicit
        # user clears are intercepted in ResumeGoal.client before forwarding.
        if not self.claimed and (method == "turn/started" or (
            method == "thread/goal/cleared" and self.goal_seen
        )):
            self.refused = True
            record(self.thread, "native" if method == "turn/started" else "manual")

    def authorize(self, latest):
        if (self.refused or not self.verified or self.sleeping or not self.turn
                or (not self.ordinary and not self.policy.resume_persistent) or self.claimed
                or latest.get("id") != self.turn
                or latest.get("status") not in ("failed", "interrupted", "completed")
                or (self.root and latest.get("rootTurnId") not in (None, self.root))
                or not claim(self.thread, self.turn)):
            self.refused = True
            record(self.thread, "manual")
            return False
        self.claimed = True
        record(self.thread, "pending")
        return True

    def continuation(self, params):
        if self.ordinary:
            return params
        params["input"][0]["text"] = PROMPT
        if self.persistent:
            params.update(model=self.model, effort="persistent")
        return params
