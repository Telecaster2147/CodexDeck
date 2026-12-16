import threading
from contextlib import closing
from unittest.mock import Mock

import pytest

from codex_auto.local_server import ResumeGoal, native_server
from codex_auto.rotation_window import RotationWindow, supports_input_recovery


@pytest.mark.parametrize("name,version,ok", [
    ("codex-tui", "0.177.3", True), ("codex-tui", "0.178.0", True),
    ("codex-tui", "0.170.0", False), ("codex-tui", None, False),
    ("other", "1.0.0", False), ("codex-tui", "not-a-version", False),
])
def test_capability(name, version, ok):
    assert supports_input_recovery({"clientInfo": {"name": name, "version": version}}) is ok


def resumed():
    goal = ResumeGoal("main", "interrupted")
    goal.client({"id": 1, "method": "thread/resume", "params": {"threadId": "main"}})
    goal.server({"id": 1, "result": {"thread": {"id": "main", "status": {"type": "idle"}}}})
    return goal


@pytest.mark.parametrize("action", ["turn/start", "turn/steer", "thread/goal/clear", "turn/interrupt"])
def test_user_action_cancels_pending_reconnect_continuation(action):
    goal = resumed()
    assert goal.reconnect_lookup("other") is None
    request = goal.reconnect_lookup("main")
    assert request["method"] == "thread/goal/get"
    assert goal.reconnect_lookup("main") is None
    goal.client({"id": 7, "method": action, "params": {"threadId": "main"}})
    response = {"id": request["id"], "result": {"goal": None}}
    assert goal.server(response)[1] is None


def test_goal_reconnect_and_native_lookup_are_mutually_exclusive():
    goal = resumed()
    goal.client({"id": 5, "method": "thread/goal/get", "params": {"threadId": "main"}})
    assert goal.reconnect_lookup("main") is None
    for goal, lookup in [(goal, 5), (resumed(), None)]:
        if lookup is None:
            lookup = goal.reconnect_lookup("main")["id"]
        _, request = goal.server({"id": lookup, "result": {
            "goal": {"threadId": "main", "status": "usageLimited"},
        }})
        assert request["method"] == "thread/goal/set"
        assert request["params"] == {"threadId": "main", "status": "active"}
        assert goal.reconnect_lookup("main") is None


def test_rejected_resume_cannot_be_mistaken_for_success():
    goal = ResumeGoal("main")
    goal.client({"id": 1, "method": "thread/resume", "params": {"threadId": "main"}})
    goal.server({"id": 1, "error": {"message": "missing"}})
    assert goal.rejected and not goal.resumed
    goal.server({"id": 1, "result": {"thread": {"id": "main"}}})
    assert not goal.resumed


def test_reconnect_waiters_are_window_local_and_shutdown_releases_pending_clients():
    one, two = RotationWindow(), RotationWindow()
    clients = [Mock() for _ in range(3)]
    targets = [Mock(), Mock()]
    for win, client, target in zip((one, two), clients, targets):
        worker = threading.Thread(target=win, args=(client,))
        worker.start()
        win.publish(target)
        worker.join(1)
        target.assert_called_once_with(client)
        assert not worker.is_alive()
    one.close()
    one(clients[2])
    clients[2].close.assert_called_once()
    targets[1].assert_called_once_with(clients[1])
    two.close()


def test_overlapping_listeners_keep_distinct_paths_across_handoffs(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    env = {"CODEX_HOME": str(tmp_path)}
    with closing(RotationWindow()) as one, closing(RotationWindow()) as two:
        with native_server("/unused", env, window=one) as (first, _):
            with native_server("/unused", env, window=two) as (second, _):
                assert first != second
                assert first.is_socket() and second.is_socket()
        with native_server("/unused", env, window=one) as (again, bridge):
            assert again == first
            one.publish(bridge)
    assert not first.exists() and not second.exists()
