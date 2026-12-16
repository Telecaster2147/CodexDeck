import sqlite3
import time
from contextlib import closing
from types import SimpleNamespace

import pytest

from codex_auto.goal_handoff import RunningGoal


def write(home, status, stamp, identity="original"):
    home.mkdir(exist_ok=True)
    with closing(sqlite3.connect(home / "goals_1.sqlite")) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS thread_goals(thread_id,goal_id,created_at_ms,status,updated_at_ms)")
        db.execute("DELETE FROM thread_goals")
        db.execute("INSERT INTO thread_goals VALUES('thread',?,1,?,?)", (identity, status, stamp))


def observed(source, status="active"):
    write(source, status, 100)
    observer = RunningGoal(source)
    observer.observe(SimpleNamespace(active=("thread", source), running_turn="turn"),
                     {"method": "turn/started", "params": {"threadId": "thread"}})
    return observer


@pytest.mark.parametrize("method", ["thread/goal/set", "thread/goal/clear", "turn/interrupt"])
def test_manual_action_invalidates_handoff(tmp_path, method):
    observer = observed(tmp_path)
    assert observer.proof("thread", "other") is None
    observer.client({"method": method})
    assert observer.proof("thread", "turn") is None
    assert observed(tmp_path, "paused").proof("thread", "turn") is None


def test_quota_pause_requires_matching_fresh_goal_in_both_homes(tmp_path):
    source, target = tmp_path / "source", tmp_path / "target"
    proof = observed(source).proof("thread", "turn")
    now = int(time.time() * 1000)
    for home in (source, target):
        write(home, "paused", now - 6000)
    assert not proof.matches(target)
    for home in (source, target):
        write(home, "paused", now)
    assert proof.matches(target)
    write(target, "paused", now, "new")
    assert not proof.matches(target)
    write(target, "complete", now)
    assert not proof.matches(target)


@pytest.mark.parametrize("case", ["quota", "manual", "changed", "different", "busy", "error"])
def test_resume_paused_goal_after_verified_quota_only(tmp_path, case):
    from codex_auto.local_server import ResumeGoal

    source, target = tmp_path / "source", tmp_path / "target"
    proof = observed(source).proof("thread", "turn")
    for home in (source, target):
        write(home, "paused", proof.observed_ms)
    resume = ResumeGoal("thread", "turn")
    resume.pause_check = lambda: proof.matches(target)
    params = {"threadId": "thread"}
    resume.client({"id": 1, "method": "thread/resume", "params": params})
    status = "active" if case == "busy" else "idle"
    resume.server({"id": 1, "result": {"thread": {"id": "thread", "status": {"type": status}}}})
    resume.client({"id": 2, "method": "thread/goal/get", "params": params})
    original = {"id": 2, "result": {"goal": {**params, "status": "paused"}}}
    response, request = resume.server(original)
    if case == "busy":
        assert (response, request) == (original, None)
        return
    assert response is None and request["method"] == "thread/turns/list"
    if case == "manual":
        resume.client({"id": 3, "method": "thread/goal/clear", "params": params})
    if case == "changed":
        write(target, "paused", proof.observed_ms, "new-goal")
    turn = {"id": "other" if case == "different" else "turn", "status": "completed"}
    result = {"error": {}} if case == "error" else {"result": {"data": [turn]}}
    response, request = resume.server({"id": request["id"], **result})
    if case != "quota":
        assert (response, request) == (original, None)
        return
    assert response is None and request["method"] == "thread/goal/set"
    assert request["params"] == {**params, "status": "active"}
    active = {"goal": {**params, "status": "active"}}
    assert resume.server({"id": request["id"], "result": active}) == ({"id": 2, "result": active}, None)
    assert resume.server(original) == (original, None)


def test_two_private_servers_transfer_quota_pause(tmp_path, monkeypatch):
    import json
    import sys
    from functools import partial

    from websockets.sync.client import unix_connect

    from codex_auto import local_server, storage

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(storage, "AUTO_DIR", tmp_path)
    binary = tmp_path / "native"
    binary.write_text(f"#!{sys.executable}\n" + """
import json, sys
def send(value):
    print(json.dumps(value), flush=True)
for line in sys.stdin:
    msg = json.loads(line)
    method = msg["method"]
    result = {}
    if method == "thread/resume":
        result = {"thread": {"id": "thread", "cwd": "/work", "status": {"type": "idle"}}}
    if method == "thread/goal/get":
        result = {"goal": {"threadId": "thread", "status": "paused"}}
    if method == "thread/turns/list":
        result = {"data": [{"id": "turn", "status": "completed"}]}
    if method == "thread/goal/set":
        result = {"goal": msg["params"]}
    if method == "begin":
        send({"method": "turn/started", "params": {"threadId": "thread", "turn": {"id": "turn"}}})
    if method == "fail":
        send({"method": "turn/completed", "params": {"threadId": "thread", "turn": {
            "id": "turn", "status": "completed", "error": {"codexErrorInfo": "usageLimitExceeded"}}}})
    send({"id": msg["id"], "result": result})
""")
    binary.chmod(0o700)
    source, target = tmp_path / "source", tmp_path / "target"
    write(source, "active", 123)

    def send(client, number, method):
        client.send(json.dumps({"id": number, "method": method, "params": {"threadId": "thread"}}))

    with local_server.native_server(str(binary), {"CODEX_HOME": str(source)}) as (sock, bridge):
        with unix_connect(sock) as client:
            send(client, 1, "thread/resume")
            assert json.loads(client.recv(timeout=3))["id"] == 1
            send(client, 2, "begin")
            assert json.loads(client.recv(timeout=3))["method"] == "turn/started"
            assert json.loads(client.recv(timeout=3))["id"] == 2
            stamp = time.time_ns() // 1_000_000
            write(source, "paused", stamp)
            send(client, 3, "fail")
            failure = bridge.failures.get(timeout=4)
            assert failure.pause and failure.interrupted_turn == "turn"

    write(target, "paused", stamp)
    with local_server.native_server(
        str(binary), {"CODEX_HOME": str(target)}, resume_goal=failure.thread_id,
        interrupted_turn=failure.interrupted_turn,
    ) as (sock, bridge):
        bridge.goal.pause_check = partial(failure.pause.matches, target)
        with unix_connect(sock) as client:
            send(client, 4, "thread/resume")
            assert json.loads(client.recv(timeout=3))["id"] == 4
            send(client, 5, "thread/goal/get")
            reply = json.loads(client.recv(timeout=3))
            assert reply["id"] == 5 and reply["result"]["goal"]["status"] == "active"
            assert bridge.goal.continuation_accepted
