"""Native connection lifecycle and foreground turn ownership."""

from __future__ import annotations

from pathlib import Path

import pytest
from test_rotation import OBSERVED, THREAD
from test_rotation import rotation as rotation

from codex_auto import runner
from codex_auto.quota_events import QuotaFailure, TurnEvents


def test_native_picker_can_disconnect_and_initialize_main_connection(tmp_path, monkeypatch):
    import json
    import sys

    from websockets.sync.client import unix_connect

    from codex_auto.local_server import native_server

    monkeypatch.setenv("HOME", str(tmp_path))
    binary = tmp_path / "fixture-codex"
    binary.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "request = json.loads(sys.stdin.readline())\n"
        "assert request['method'] == 'initialize'\n"
        "print(json.dumps({'id': request['id'], 'result': {'pid': os.getpid()}}), flush=True)\n"
        "sys.stdin.read()\n"
    )
    binary.chmod(0o700)
    pids = []
    with native_server(str(binary), {}) as (socket, _):
        for request_id in (1, 2):
            with unix_connect(socket, uri="ws://localhost") as conn:
                conn.send(json.dumps({"id": request_id, "method": "initialize"}))
                reply = json.loads(conn.recv(timeout=4))
                assert reply["id"] == request_id
                pids.append(reply["result"]["pid"])
    assert pids[0] != pids[1]


def test_existing_home_daemon_is_reused_across_launches(tmp_path, monkeypatch):
    import json
    import os
    import threading
    from hashlib import sha256
    from tempfile import TemporaryDirectory

    from websockets.sync.client import unix_connect
    from websockets.sync.server import unix_serve

    from codex_auto import local_server

    monkeypatch.setenv("HOME", str(tmp_path))
    control = tmp_path / "app-server-control"
    control.mkdir(mode=0o700)
    alias = control / "app-server-control.sock"
    digest = sha256(os.fsencode(alias)).hexdigest()
    requests = []

    def daemon(conn):
        for message in conn:
            request = json.loads(message)
            requests.append(request["method"])
            conn.send(json.dumps({"id": request["id"], "result": {"daemon": True}}))

    with TemporaryDirectory(prefix=".daemon-test-", dir=Path.cwd()) as directory:
        # Keep the real Unix socket within the Linux address limit on deep CI checkouts.
        root = Path("/proc/self/cwd") / Path(directory).name
        monkeypatch.setattr(local_server, "_daemon_socket_root", lambda: root)
        alias.symlink_to(root / "unverified")
        assert local_server._local_daemon_socket(tmp_path) is None
        alias.unlink()
        alias.symlink_to(root / digest)
        with unix_serve(daemon, root / digest) as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                for _ in range(2):
                    with local_server.native_server(
                        "/no-private-backend", {"CODEX_HOME": str(tmp_path)}
                    ) as (sock, _):
                        with unix_connect(sock, uri="ws://localhost") as conn:
                            conn.send('{"id":1,"method":"thread/resume"}')
                            assert json.loads(conn.recv(timeout=3)) == {
                                "id": 1,
                                "result": {"daemon": True},
                            }
            finally:
                server.shutdown()
                worker.join(timeout=3)
    assert requests == ["thread/resume", "thread/resume"]


def test_private_backend_releases_inherited_writer_on_disconnect(tmp_path, monkeypatch):
    import fcntl
    import json
    import sys
    import time

    from websockets.sync.client import unix_connect

    from codex_auto.local_server import native_server

    monkeypatch.setenv("HOME", str(tmp_path))
    lock_path = tmp_path / "writer.lock"
    backend = tmp_path / "backend"
    child_code = (
        "import fcntl, time; "
        f"lock = open({str(lock_path)!r}, 'w'); "
        "fcntl.flock(lock, fcntl.LOCK_EX); "
        "print('{\"ready\":true}', flush=True); "
        "time.sleep(30)"
    )
    backend.write_text(
        f"#!{sys.executable}\n"
        "import subprocess, sys\n"
        "sys.stdin.readline()\n"
        f"subprocess.Popen([sys.executable, '-c', {child_code!r}])\n"
        "sys.stdin.read()\n"
    )
    backend.chmod(0o700)
    with native_server(str(backend), {}) as (sock, _):
        with unix_connect(sock, uri="ws://localhost") as conn:
            conn.send('{"id":1,"method":"initialize"}')
            assert json.loads(conn.recv(timeout=3)) == {"ready": True}
    with lock_path.open() as lock:
        deadline = time.monotonic() + 2
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.01)


def test_private_app_server_stderr_goes_to_log_not_terminal(tmp_path, monkeypatch, capfd):
    import sys

    from websockets.sync.client import unix_connect

    from codex_auto import local_server, storage

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(storage, "AUTO_DIR", tmp_path)
    backend = tmp_path / "native"
    backend.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        "print('app-server diagnostic', file=sys.stderr, flush=True)\n"
        "for line in sys.stdin: print(line.strip(), flush=True)\n"
    )
    backend.chmod(0o700)
    with local_server.native_server(str(backend), {"CODEX_HOME": str(tmp_path)}) as (sock, _):
        with unix_connect(sock, uri="ws://localhost") as conn:
            conn.send('{"id":1,"method":"initialize"}')
            assert '"initialize"' in conn.recv(timeout=3)
    assert "app-server diagnostic" not in capfd.readouterr().err
    assert "app-server stderr: app-server diagnostic" in (tmp_path / "codex-auto.log").read_text()


def test_switch_callback_waits_for_successful_native_thread_open(tmp_path, monkeypatch):
    import json
    import sys

    from websockets.sync.client import unix_connect

    from codex_auto.local_server import native_server

    monkeypatch.setenv("HOME", str(tmp_path))
    binary = tmp_path / "native"
    binary.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    req = json.loads(line)\n"
        "    reply = {'error': {'message': 'rejected'}} if req['id'] == 1 else "
        "{'result': {'thread': {'id': 'opened'}}}\n"
        "    print(json.dumps({'id': req['id'], **reply}), flush=True)\n"
    )
    binary.chmod(0o700)
    opened = []
    with native_server(
        str(binary), {"CODEX_HOME": str(tmp_path)}, on_thread_opened=lambda: opened.append(True),
    ) as (sock, _):
        with unix_connect(sock, uri="ws://localhost") as conn:
            for request_id, method, callbacks in (
                (0, "thread/read", []),
                (1, "thread/resume", []),
                (2, "thread/resume", [True]),
                (3, "thread/start", [True]),
            ):
                conn.send(json.dumps({"id": request_id, "method": method}))
                assert json.loads(conn.recv(timeout=3))["id"] == request_id
                assert opened == callbacks


def test_interactive_daemon_start_reuses_a_verified_socket(tmp_path, monkeypatch):
    from unittest.mock import Mock

    from codex_auto import local_server

    endpoint = tmp_path / "native.sock"
    socket = Mock(return_value=endpoint)
    launch = Mock(return_value=runner.subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(local_server, "_local_daemon_socket", socket)
    monkeypatch.setattr(local_server.subprocess, "run", launch)

    env = {"CODEX_HOME": str(tmp_path)}
    local_server.ensure_local_daemon("/native", env)
    launch.assert_not_called()
    assert local_server.LocalServer("/native", env).daemon_socket == endpoint

    socket.return_value = None
    local_server.ensure_local_daemon("/native", env)
    launch.assert_not_called()
    assert local_server.LocalServer("/native", env).daemon_socket is None
    env["CODEX_AUTO_PERSIST_DAEMON"] = "1"
    local_server.ensure_local_daemon("/native", env)
    assert launch.call_args.args[0] == ["/native", "app-server", "daemon", "start"]
    assert launch.call_args.kwargs["env"] == env


def test_goal_set_reselects_open_thread_and_ignores_other_windows():
    events = TurnEvents()
    for number, tid in enumerate((THREAD, "another")):
        events.client({"id": number, "method": "thread/resume", "params": {"threadId": tid}})
        events.server({"id": number, "result": {"thread": {"id": tid, "cwd": "/work"}}}, OBSERVED)
    events.client({"id": 3, "method": "thread/goal/set", "params": {"threadId": THREAD}})
    for tid in ("another", THREAD):
        event = {
            "method": "thread/goal/updated",
            "params": {"threadId": tid, "goal": {"threadId": tid, "status": "usageLimited"}},
        }
        failure = events.server(event, OBSERVED)
        if tid == THREAD:
            assert failure == QuotaFailure(THREAD, Path("/work"), None)
        else:
            assert failure is None


def test_goal_rotation_survives_missing_notifications(tmp_path, monkeypatch):
    import json
    import sqlite3
    import sys
    import time

    from websockets.sync.client import unix_connect

    from codex_auto import local_server, storage

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(storage, "AUTO_DIR", tmp_path)
    binary = tmp_path / "native"
    binary.write_text(
        f"#!{sys.executable}\n"
        "import sys, json\n"
        "for line in sys.stdin:\n"
        "    msg = json.loads(line)\n"
        "    thread = {'id': msg['params']['threadId'], 'cwd': '/work'}\n"
        "    print(json.dumps({'id': msg['id'], 'result': {'thread': thread}}), flush=True)\n"
    )
    binary.chmod(0o700)
    with sqlite3.connect(tmp_path / "goals_1.sqlite") as db:
        db.execute("CREATE TABLE thread_goals(thread_id TEXT PRIMARY KEY,status TEXT,updated_at_ms INTEGER)")
        db.execute("INSERT INTO thread_goals VALUES (?, 'usage_limited', 1)", (THREAD,))
        db.commit()
        assert not local_server._limited_goal(tmp_path, THREAD, time.time_ns())
        with local_server.native_server(str(binary), {"CODEX_HOME": str(tmp_path)}) as (sock, bridge):
            with unix_connect(sock, uri="ws://localhost") as conn:
                for i, method in enumerate(("thread/resume", "thread/goal/set")):
                    conn.send(json.dumps({"id": i, "method": method, "params": {"threadId": THREAD}}))
                    assert json.loads(conn.recv(timeout=4))["id"] == i
                db.execute("UPDATE thread_goals SET updated_at_ms=?", (time.time_ns() // 1_000_000,))
                db.commit()
                assert bridge.failures.get(timeout=5) == QuotaFailure(THREAD, Path("/work"), None)
                assert bridge.failures.empty()


@pytest.mark.parametrize("fields", [
    {"parentThreadId": THREAD}, {"threadSource": "subagent"}, {"source": {"subAgent": {}}},
    {"threadSource": "guardian_review"}, {"threadSource": "tui_side_chat"}, {"ephemeral": True},
])
def test_background_thread_never_owns_main_quota(fields):
    events = TurnEvents()
    events.client({"id": 1, "method": "thread/resume", "params": {"threadId": THREAD}})
    events.server({"id": 1, "result": {"thread": {"id": THREAD, "cwd": "/work"}}}, OBSERVED)
    events.client({"id": 2, "method": "thread/goal/set", "params": {"threadId": THREAD}})
    events.server({"method": "turn/started", "params": {"threadId": THREAD, "turn": {"id": "main"}}}, OBSERVED)
    events.client({"id": 3, "method": "thread/resume", "params": {"threadId": "child"}})
    child = {"id": "child", "cwd": "/work", **fields}
    events.server({"id": 3, "result": {"thread": child}}, OBSERVED)
    events.client({"id": 4, "method": "turn/start", "params": {"threadId": "child"}})
    assert events.active == (THREAD, Path("/work"))
    assert events.goal_thread == THREAD and events.running_turn == "main"
    error = {"codexErrorInfo": "usageLimitExceeded"}
    for tid, turn in (("child", "child-turn"), (THREAD, "stale"), (THREAD, "main")):
        failure = events.server({"method": "error", "params": {
            "threadId": tid, "turnId": turn, "error": error, "willRetry": False,
        }}, OBSERVED)
        assert bool(failure) == (turn == "main")


def test_late_open_and_turn_replies_do_not_replace_foreground():
    events = TurnEvents()
    for i, thread in enumerate(("first", "second")):
        events.client({"id": i, "method": "thread/resume", "params": {"threadId": thread}})
    for i, thread in ((1, "second"), (0, "first")):
        events.server({"id": i, "result": {"thread": {"id": thread, "cwd": "/work"}}}, OBSERVED)
    assert events.active[0] == "second"
    events.client({"id": 2, "method": "turn/start", "params": {"threadId": "first"}})
    events.client({"id": 3, "method": "turn/start", "params": {"threadId": "second"}})
    error = {"codexErrorInfo": "usageLimitExceeded"}
    assert events.server({"id": 2, "error": error}, OBSERVED) is None
    assert events.server({"id": 3, "error": error}, OBSERVED).thread_id == "second"


def test_ordinary_turn_log_recovery_without_notification(tmp_path, monkeypatch):
    import json
    import sqlite3
    import sys
    import time

    from websockets.sync.client import unix_connect

    from codex_auto import local_server, storage

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(storage, "AUTO_DIR", tmp_path)
    binary = tmp_path / "native"
    binary.write_text(
        f"#!{sys.executable}\n"
        "import sys, json\n"
        "for line in sys.stdin:\n"
        "    msg = json.loads(line)\n"
        "    thread = {'id': msg['params']['threadId'], 'cwd': '/work', "
        "'turns': [{'id': 'running', 'status': 'inProgress'}]}\n"
        "    print(json.dumps({'id': msg['id'], 'result': {'thread': thread}}), flush=True)\n"
    )
    binary.chmod(0o700)
    with sqlite3.connect(tmp_path / "logs_2.sqlite") as db:
        db.execute("CREATE TABLE logs(id INTEGER PRIMARY KEY, ts, ts_nanos, target, thread_id, feedback_log_body)")
        with local_server.native_server(str(binary), {"CODEX_HOME": str(tmp_path)}) as (sock, bridge):
            with unix_connect(sock, uri="ws://localhost") as conn:
                conn.send(json.dumps({"id": 1, "method": "thread/resume", "params": {"threadId": THREAD}}))
                assert json.loads(conn.recv(timeout=3))["id"] == 1
                stamp, nanos = divmod(time.time_ns(), 10**9)
                for tid, turn in ((THREAD, "running"), (THREAD, "old"), ("child", "running")):
                    db.execute(
                        "INSERT INTO logs VALUES(NULL,?,?,?,?,?)",
                        (stamp, nanos, "codex_core::session::turn", tid,
                         f"turn.id={turn}}}: Turn error: You’ve hit your usage limit. Try again in 2 minutes."),
                    )
                db.commit()
                assert bridge.failures.get(timeout=5) == QuotaFailure(
                    THREAD, Path("/work"), stamp + 120, interrupted_turn="running",
                )
                assert bridge.failures.empty()


def test_turn_start_reply_identifies_turn_without_start_notification():
    events = TurnEvents()
    events.client({"id": 1, "method": "thread/resume", "params": {"threadId": THREAD}})
    events.server({"id": 1, "result": {"thread": {"id": THREAD, "cwd": "/work"}}}, OBSERVED)
    events.client({"id": 2, "method": "turn/start", "params": {"threadId": THREAD}})
    events.server({"id": 2, "result": {"turn": {"id": "current", "status": "inProgress"}}}, OBSERVED)
    assert events.running_turn == "current"


def test_new_frontend_commits_rotation_only_after_opening_original_thread(tmp_path, monkeypatch):
    import json
    import sys

    from websockets.sync.client import unix_connect

    from codex_auto.local_server import native_server

    monkeypatch.setenv("HOME", str(tmp_path))
    binary = tmp_path / "fixture"
    binary.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    req = json.loads(line)\n"
        "    thread = {'id': req['params'].get('threadId', 'unrelated'), 'cwd': '/work'}\n"
        "    print(json.dumps({'id': req['id'], 'result': {'thread': thread}}), flush=True)\n"
    )
    binary.chmod(0o700)
    opens = []
    with native_server(
        str(binary), {"CODEX_HOME": str(tmp_path)}, resume_goal=THREAD,
        on_thread_opened=lambda: opens.append(True), observe_sessions=False,
    ) as (sock, _):
        with unix_connect(sock, uri="ws://localhost") as conn:
            for key, (method, params) in enumerate([
                ("thread/start", {}), ("thread/resume", {"threadId": "other"}),
                ("thread/resume", {"threadId": THREAD}),
            ], 1):
                conn.send(json.dumps({"id": key, "method": method, "params": params}))
                assert json.loads(conn.recv(timeout=4))["id"] == key
                assert opens == ([True] if key == 3 else [])
