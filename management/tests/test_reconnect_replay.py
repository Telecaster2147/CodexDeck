"""Exercise both orders of native receipts without touching user input."""

import pytest

from codex_auto.local_server import ResumeGoal
from codex_auto.reconnect_replay import ReconnectReplay


def setup_replay():
    goal = ResumeGoal("main", "previous")
    gate = ReconnectReplay(goal)
    goal.client({"method": "thread/resume", "id": 3, "params": {"threadId": "main"}})
    reply = {"id": 3, "result": {
        "thread": {"id": "main", "status": {"type": "idle"}},
        "turnsBackwardsCursor": "before",
    }}
    goal.server(reply)
    assert gate.begin(reply, "main")["method"] == "thread/goal/get"
    return gate


def receive(gate, message):
    _, request = gate.goal.server(message)
    return gate.observe(message, request), request


def started(thread="main"):
    return {"method": "turn/started", "params": {
        "threadId": thread, "turn": {"id": "new", "status": "inProgress"},
    }}


def page(thread="main", cursor="before"):
    return {"method": "thread/turns/list", "params": {
        "threadId": thread, "sortDirection": "desc", "cursor": cursor,
    }}


@pytest.mark.parametrize("ack_first", [True, False])
@pytest.mark.parametrize("status", ["usageLimited", "paused", None])
def test_confirmed_turn_before_first_page(ack_first, status):
    gate = setup_replay()
    goal = gate.goal
    goal.pause_check = lambda: True
    goal.handoff_summary = "child pending"
    value = {"threadId": "main", "status": status} if status else None
    release, request = receive(gate, {"id": goal.reconnect_id, "result": {"goal": value}})
    assert release is None
    if status != "usageLimited":
        assert request["id"] == goal.history_id
        release, request = receive(gate, {"id": goal.history_id, "result": {
            "data": [{"id": "previous", "status": "failed"}],
        }})
        assert release is None
    if status:
        assert request["method"] == "thread/goal/set"
        result = {"goal": {"threadId": "main", "status": "active"}}
    else:
        assert request["params"]["input"][0]["text"] == "continue"
        result = {"turn": {"id": "new"}}
    ack = {"id": request["id"], "result": result}
    assert receive(gate, started("other")) == (None, None)
    first, second = (ack, started()) if ack_first else (started(), ack)
    assert receive(gate, first) == (None, None)
    release, reminder = receive(gate, second)
    assert release["id"] == 3 and release["result"]["thread"]["status"]["type"] == "active"
    assert reminder["method"] == "turn/steer"
    assert not gate.refresh_page(page("other"))
    fresh = page()
    assert gate.refresh_page(fresh)
    assert "cursor" not in fresh["params"]
    assert not gate.refresh_page(page())
    assert gate.fail() is None


def test_pause_and_newer_turn_leave_native_resume_alone():
    gate = setup_replay()
    value = {"threadId": "main", "status": "paused"}
    original = gate.held
    assert receive(gate, {"id": gate.goal.reconnect_id, "result": {"goal": value}}) == (original, None)
    gate = setup_replay()
    original = gate.held
    receive(gate, {"id": gate.goal.reconnect_id, "result": {"goal": None}})
    assert receive(gate, {"id": gate.goal.history_id, "result": {
        "data": [{"id": "later", "status": "completed"}],
    }}) == (original, None)
    assert not gate.refresh_page(page())


def test_timeout_is_local_and_late_lookup_cannot_restart_work():
    gate, other = setup_replay(), setup_replay()
    assert gate.fail()["error"]["code"] == -32600
    assert gate.fail() is None
    assert receive(gate, {"id": gate.goal.reconnect_id, "result": {"goal": None}}) == (None, None)
    assert other.held is not None


@pytest.mark.parametrize("result", [{}, {"goal": {"threadId": "wrong"}}, None])
def test_unknown_goal_reply_never_exposes_idle_success(result):
    gate = setup_replay()
    release, request = receive(gate, {"id": gate.goal.reconnect_id, "result": result})
    assert request is None and release["error"]["code"] == -32600


@pytest.mark.parametrize("action", ["turn/interrupt", "thread/goal/clear", "turn/start"])
def test_original_input_or_cancel_preempts_pending_resume(action):
    gate = setup_replay()
    gate.goal.client({"method": action, "params": {"threadId": "main"}})
    release, request = receive(gate, {"id": gate.goal.reconnect_id, "result": {"goal": None}})
    assert request is None and release["id"] == 3
    assert not gate.refresh_page(page())


def test_concurrent_activity_and_independent_history_queries():
    gate = setup_replay()
    assert receive(gate, started()) == (None, None)
    release, request = receive(gate, {"id": gate.goal.reconnect_id, "result": {"goal": None}})
    assert request is None and release["result"]["thread"]["status"]["type"] == "active"
    query = page(cursor="unrelated")
    assert not gate.refresh_page(query)
    assert query["params"]["cursor"] == "unrelated"
    assert not gate.refresh_page(page())


def test_rejected_activation_does_not_consume_tab_or_send_continue():
    gate = setup_replay()
    value = {"threadId": "main", "status": "usageLimited"}
    _, request = receive(gate, {"id": gate.goal.reconnect_id, "result": {"goal": value}})
    release, request = receive(gate, {"id": request["id"], "error": {"message": "unavailable"}})
    assert release["error"]["code"] == -32600 and request is None
    assert not gate.goal.continuation_accepted
