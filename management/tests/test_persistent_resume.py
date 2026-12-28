from dataclasses import replace

import pytest

from codex_auto.reconnect_replay import ReconnectReplay
from codex_auto.recovery_policy import RecoveryPolicy
from codex_auto.recovery_receipts import recovery_label
from codex_auto.resume_coordinator import PROMPT, ResumeCoordinator
from codex_auto.resume_goal import ResumeGoal


@pytest.fixture(autouse=True)
def private_state(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))


def resume(effort="persistent", *, status="idle", downgrade=False, sleeping=False):
    goal = ResumeGoal("main", "old")
    goal.coordinator = ResumeCoordinator(
        "main", "old", "model", replace(RecoveryPolicy(), allow_downgrade=downgrade),
        sleeping=sleeping, root="root",
    )
    replay = ReconnectReplay(goal)
    goal.client({"id": 1, "method": "thread/resume", "params": {"threadId": "main"}})
    reply = {"id": 1, "result": {"model": "model", "reasoningEffort": effort,
                                "thread": {"id": "main", "status": {"type": status}}}}
    goal.server(reply)
    replay.begin(reply, "main")
    return replay


def prepare(replay, status=None, **changes):
    goal = replay.goal
    data = {"threadId": "main", "status": status} if status else None
    lookup = {"id": goal.reconnect_id, "result": {"goal": data}}
    _, request = goal.server(lookup)
    replay.observe(lookup, request)
    if request is None:
        return
    assert request["method"] == "thread/turns/list"
    latest = {"id": "old", "rootTurnId": "root", "status": "failed", **changes}
    message = {"id": goal.history_id, "result": {"data": [latest]}}
    _, request = goal.server(message)
    replay.observe(message, request)
    return request


@pytest.mark.parametrize("effort", ["high", None, "unknown"])
def test_no_silent_downgrade(effort):
    gate = resume(effort)
    assert gate.goal.rejected and not gate.held
    assert not prepare(gate)


def test_fallback_requires_opt_in_and_confirmed_effort():
    assert resume(None, downgrade=True).goal.rejected
    assert "effort" not in prepare(resume("high", downgrade=True))["params"]


@pytest.mark.parametrize("status", ["paused", "active", "complete", "blocked"])
def test_existing_goal_is_respected(status):
    assert not prepare(resume(), status)


def test_recheck_and_claim_before_activation_or_start():
    assert not prepare(resume(status="active"))
    assert not prepare(resume(sleeping=True))
    assert not prepare(resume(), id="newer")
    assert not prepare(resume(), rootTurnId="other")
    gate = resume()
    request = prepare(gate)
    assert request["params"] == {"threadId": "main", "model": "model",
                                 "effort": "persistent", "input": [{"type": "text", "text": PROMPT}]}
    assert gate.fail()
    assert not prepare(resume())
    assert not prepare(resume(), "usageLimited")


def test_native_recovery_and_explicit_stop_win_races():
    gate = resume()
    gate.goal.server({"method": "turn/started", "params": {
        "threadId": "main", "turn": {"id": "daemon", "turnTrigger": "daemon_recovery"}}})
    assert not prepare(gate)
    for method in ("turn/interrupt", "thread/goal/clear", "thread/settings/update"):
        gate = resume()
        gate.goal.client({"method": method, "params": {"threadId": "main"}})
        assert not prepare(gate)
    gate = resume()
    gate.goal.server({"method": "thread/settings/updated", "params": {
        "threadId": "main", "threadSettings": {"effort": "low"}}})
    assert not prepare(gate)


def test_goal_is_activated_once_and_only_confirmed_by_start():
    gate = resume()
    request = prepare(gate, "usageLimited")
    assert request["method"] == "thread/goal/set"
    gate.goal.server({"id": request["id"], "result": {
        "goal": {"threadId": "main", "status": "active"}}})
    assert recovery_label("main", "en") == "Awaiting resume receipt"
    gate.goal.server({"method": "turn/started", "params": {"threadId": "main", "turn": {"id": "new"}}})
    assert recovery_label("main", "en") == "Continuation confirmed"
    assert not prepare(resume(), "usageLimited")


def test_recovery_checks_workspace_and_existing_permissions(tmp_path):
    expected = {"approvalPolicy": "on-request", "sandbox": {"type": "readOnly"}}
    coordinator = ResumeCoordinator("main", "old", "model", RecoveryPolicy(),
                                    cwd=tmp_path, permissions=expected)
    result = {"model": "model", "reasoningEffort": "persistent", "cwd": str(tmp_path),
              "thread": {"id": "main", "status": {"type": "idle"}}, **expected}
    assert not coordinator.confirm({**result, "cwd": "/elsewhere"})
    assert not coordinator.confirm({**result, "sandbox": {"type": "dangerFullAccess"}})
    assert coordinator.confirm(result)
    coordinator.observe({"method": "thread/settings/updated", "params": {
        "threadId": "main", "threadSettings": {"approvalPolicy": "never"}}})
    assert not coordinator.authorize({"id": "old", "status": "failed"})


def test_initial_clear_without_a_goal_does_not_cancel_recovery():
    gate = resume()
    gate.goal.server({"method": "thread/goal/cleared", "params": {"threadId": "main"}})
    assert prepare(gate)["method"] == "turn/start"


@pytest.mark.parametrize("status", [None, "usageLimited"])
def test_ordinary_automatic_recovery_shares_claim_with_persistent(status):
    def ordinary():
        replay = resume()
        replay.goal.coordinator = None
        replay.goal.automatic = True
        return replay

    assert not prepare(ordinary(), "complete")
    assert not prepare(ordinary(), status, id="other")
    request = prepare(ordinary(), status)
    assert request["method"] == ("turn/start" if status is None else "thread/goal/set")
    assert not prepare(ordinary(), status)
    assert not prepare(resume(), status)


@pytest.mark.parametrize("before", [None, "usageLimited"])
@pytest.mark.parametrize("after", [None, "paused", "active", "complete"])
def test_goal_changed_by_another_window_during_history_check(before, after):
    goal = resume().goal
    original = {"threadId": "main", "status": before} if before else None
    lookup = {"id": goal.reconnect_id, "result": {"goal": original}}
    _, request = goal.server(lookup)
    assert request["method"] == "thread/turns/list"
    params = {"threadId": "main"}
    if after:
        params["goal"] = {"threadId": "main", "status": after}
    goal.server({"method": "thread/goal/updated" if after else "thread/goal/cleared", "params": params})
    reply, request = goal.server({"id": goal.history_id, "result": {
        "data": [{"id": "old", "status": "failed"}]}})
    assert not request
    assert reply == (lookup if before else None)


@pytest.mark.parametrize("key", ["reasoningEffort", "reasoning_effort"])
def test_alternative_settings_notification_cancels_recovery(key):
    gate = resume()
    gate.goal.server({"method": "thread/settings/updated", "params": {
        "threadId": "main", "threadSettings": {key: "high"}}})
    assert not prepare(gate)


@pytest.mark.parametrize("settings", [{"effort": "low"}, {"model": "changed"}])
def test_opted_in_fallback_must_still_match_verified_mode(settings):
    gate = resume("high", downgrade=True)
    gate.goal.server({"method": "thread/settings/updated", "params": {
        "threadId": "main", "threadSettings": settings}})
    assert not prepare(gate)


def test_unverified_readback_cannot_inherit_a_previous_confirmation():
    gate = resume().goal.coordinator
    assert gate.verified
    assert not gate.confirm({"thread": {"id": "wrong"}})
    assert not gate.authorize({"id": "old", "status": "failed"})
