"""A finished Goal can precede unrelated user work on the same thread."""

import pytest

from codex_auto.reconnect_replay import ReconnectReplay
from codex_auto.recovery_policy import RecoveryPolicy
from codex_auto.resume_coordinator import PROMPT, ResumeCoordinator
from codex_auto.resume_goal import ResumeGoal

DONE = {"threadId": "main", "status": "complete", "createdAt": 80, "updatedAt": 100}
TURN = {"id": "later", "status": "completed", "startedAt": 101, "items": [{"type": "userMessage"}]}


@pytest.fixture(autouse=True)
def private_state(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_AUTO_DIR", str(tmp_path))


def reconnect(persistent=False):
    goal = ResumeGoal("main", "later")
    goal.automatic = True
    if persistent:
        goal.coordinator = ResumeCoordinator("main", "later", "model", RecoveryPolicy())
    replay = ReconnectReplay(goal)
    goal.client({"method": "thread/resume", "id": 1, "params": {"threadId": "main"}})
    reply = {"id": 1, "result": {"model": "model", "reasoningEffort": "persistent",
                                "thread": {"id": "main", "status": {"type": "idle"}}}}
    goal.server(reply)
    replay.begin(reply, "main")
    return replay


def updated(goal=DONE, turn=None):
    return {"method": "thread/goal/updated",
            "params": {"threadId": "main", "turnId": turn, "goal": goal}}


def receive(replay, message):
    _, request = replay.goal.server(message)
    replay.observe(message, request)
    return request


def lookup(replay, goal=DONE):
    return receive(replay, {"id": replay.goal.reconnect_id, "result": {"goal": goal}})


def history(replay, turn=TURN):
    return receive(replay, {"id": replay.goal.history_id, "result": {"data": [turn]}})


@pytest.mark.parametrize("persistent", [False, True])
@pytest.mark.parametrize("status", ["failed", "completed", "interrupted"])
def test_later_user_work_resumes_once_without_reopening_goal(persistent, status):
    for first in (True, False):
        replay = reconnect(persistent)
        receive(replay, updated())
        assert lookup(replay)["method"] == "thread/turns/list"
        request = history(replay, {**TURN, "status": status})
        if not first:
            assert request is None
            continue
        assert request["method"] == "turn/start"
        assert request["params"]["input"][0]["text"] == (PROMPT if persistent else "continue")
        assert request["params"].get("effort") == ("persistent" if persistent else None)
        assert history(replay) is None


@pytest.mark.parametrize("change", [
    {"startedAt": 100}, {"startedAt": 99}, {"startedAt": None}, {"startedAt": "101"},
    {"items": []}, {"items": None}, {"items": [{"type": "agentMessage"}]},
    {"turnTrigger": "goal"}, {"turnTrigger": "daemon_recovery"},
    {"id": "another"}, {"status": "inProgress"},
])
def test_requires_later_user_turn_and_exact_interruption(change):
    replay = reconnect()
    assert lookup(replay)["method"] == "thread/turns/list"
    assert not history(replay, {**TURN, **change})


@pytest.mark.parametrize("event", [
    updated(turn="later"), updated({**DONE, "updatedAt": 102}),
    {"method": "thread/goal/cleared", "params": {"threadId": "main"}},
    {"method": "turn/started", "params": {"threadId": "main", "turn": {"id": "native"}}},
])
def test_changes_during_history_prevent_continuation(event):
    replay = reconnect(True)
    assert lookup(replay)["method"] == "thread/turns/list"
    receive(replay, event)
    assert not history(replay)


@pytest.mark.parametrize("data", [
    None, {**DONE, "updatedAt": 101}, {**DONE, "threadId": "other"},
    {**DONE, "updatedAt": None}, {**DONE, "updatedAt": True},
])
def test_lookup_must_confirm_announced_completion(data):
    replay = reconnect()
    receive(replay, updated())
    assert not lookup(replay, data)
    assert not history(replay)


def test_late_snapshot_and_duplicate_lookup_do_not_steal_history():
    replay = reconnect(True)
    assert lookup(replay)["method"] == "thread/turns/list"
    receive(replay, updated())
    replay.goal.client({"method": "thread/goal/get", "id": 2, "params": {"threadId": "main"}})
    assert not receive(replay, {"id": 2, "result": {"goal": DONE}})
    assert history(replay)["method"] == "turn/start"


@pytest.mark.parametrize("source_changed", [True, False])
def test_completion_rechecked_across_homes_before_claim(tmp_path, source_changed):
    import sqlite3
    from contextlib import closing
    from functools import partial

    from codex_auto.goal_handoff import same_completion

    source, target = tmp_path / "from", tmp_path / "to"
    for home in (source, target):
        home.mkdir()
        with closing(sqlite3.connect(home / "goals_1.sqlite")) as db, db:
            db.execute("CREATE TABLE thread_goals(thread_id,goal_id,created_at_ms,status,updated_at_ms)")
            db.execute("INSERT INTO thread_goals VALUES('main','original',80001,'complete',100999)")
    check = partial(same_completion, source, target, "main")
    assert check((80, 100))
    assert not check((80, 99))
    replay = reconnect()
    replay.goal.completion_check = check
    assert lookup(replay)["method"] == "thread/turns/list"
    changed = source if source_changed else target
    with closing(sqlite3.connect(changed / "goals_1.sqlite")) as db, db:
        db.execute("UPDATE thread_goals SET goal_id='other'")
    assert not history(replay)
    assert not (tmp_path / "recovery" / "claims.sqlite").exists()


@pytest.mark.parametrize("method", ["turn/interrupt", "thread/goal/clear", "turn/start"])
def test_user_action_takes_priority_over_historical_completion(method):
    replay = reconnect()
    assert lookup(replay)["method"] == "thread/turns/list"
    replay.goal.client({"method": method, "params": {"threadId": "main"}})
    assert history(replay) is None
