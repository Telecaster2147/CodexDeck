from pathlib import Path

import pytest
from test_rotation import THREAD, shared_rollout
from test_rotation import rotation as rotation

from codex_auto import runner
from codex_auto.quota_events import QuotaFailure
from codex_auto.recovery_policy import RecoveryPolicy
from codex_auto.resume_goal import ResumeGoal


@pytest.mark.parametrize("status", [None, "paused", "usageLimited"])
@pytest.mark.parametrize("case", ["changed", "drift", "missing", "native", "matching", "legacy"])
def test_ordinary_handoff_checks_before_sending(rotation, monkeypatch, status, case):
    shared_rollout()
    monkeypatch.setenv("CODEX_AUTO_DIR", str(Path.home()))
    monkeypatch.setattr(runner, "_prepare_resume", lambda *a, **kw: True)
    monkeypatch.setattr(runner, "load_policy", lambda *_: RecoveryPolicy(
        resume_persistent=False, review_children=False,
    ))
    goal = ResumeGoal(THREAD, "old")
    goal.automatic = True
    goal.pause_check = lambda: True

    def run(binary, args, home, **kwargs):
        if home.name == ".codex":
            return runner.EXHAUSTED, QuotaFailure(
                THREAD, Path.home(), None, interrupted_turn="old",
                permissions=None if case == "legacy" else {"approvalsReviewer": "user"},
            )
        goal.coordinator = kwargs.get("coordinator")
        return 0, None

    monkeypatch.setattr(runner, "_run_session", run)
    assert runner.run_rotation("/fixture", [], ".codex", "work") == 0
    goal.client({"method": "thread/resume", "id": 1, "params": {"threadId": THREAD}})
    result = {"thread": {"id": THREAD, "status": {"type": "idle"}, "cwd": str(Path.home())}}
    if case not in ("missing", "legacy"):
        result["approvalsReviewer"] = "auto_review" if case == "changed" else "user"
    goal.server({"id": 1, "result": result})
    if case in ("missing", "changed"):
        assert goal.rejected and not goal.reconnect_lookup(THREAD)
        return
    assert goal.reconnect_lookup(THREAD)
    data = {"threadId": THREAD, "status": status} if status else None
    _, request = goal.server({"id": goal.reconnect_id, "result": {"goal": data}})
    assert request["method"] == "thread/turns/list"
    if case == "native":
        goal.server({"method": "turn/started", "params": {
            "threadId": THREAD, "turn": {"id": "native"}}})
    if case == "drift":
        goal.server({"method": "thread/settings/updated", "params": {
            "threadId": THREAD, "threadSettings": {"approvalsReviewer": "auto_review"}}})
    _, request = goal.server({"id": goal.history_id, "result": {
        "data": [{"id": "old", "status": "failed"}]}})
    if case in ("native", "drift"):
        assert request is None
    elif status:
        assert request["method"] == "thread/goal/set"
    else:
        assert request["method"] == "turn/start"
        assert request["params"] == {"threadId": THREAD, "input": [{"type": "text", "text": "continue"}]}
