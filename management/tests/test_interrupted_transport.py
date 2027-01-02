"""Replay an applied but unacknowledged action across the local native bridge."""

import json
import sys

import pytest
from websockets.sync.client import unix_connect

from codex_auto import local_server


@pytest.mark.parametrize("kind", ["mcp", "approval"])
def test_source_retains_control_after_an_unresolved_action(tmp_path, monkeypatch, kind):
    trace = tmp_path / "trace"
    backend = tmp_path / "backend"
    backend.write_text(f"""#!{sys.executable}
import json
import sys
from pathlib import Path

trace = Path({str(trace)!r})
def emit(message):
    print(json.dumps(message), flush=True)

for line in sys.stdin:
    request = json.loads(line)
    method = request.get("method", "answer")
    with trace.open("a") as output:
        print(method, file=output)
    if method != "thread/resume":
        emit({{"id": request["id"], "result": {{}}}})
        continue
    emit({{"id": 1, "result": {{"thread": {{"id": "main", "cwd": "/work"}}}}}})
    params = {{"threadId": "main", "turnId": "live"}}
    emit({{"method": "turn/started", "params": {{**params, "turn": {{"id": "live"}}}}}})
    if {kind!r} == "mcp":
        item = {{"type": "mcpToolCall", "id": "write", "status": "inProgress"}}
        emit({{"method": "item/started", "params": {{**params, "item": item}}}})
        with trace.open("a") as output:
            print("applied", file=output)
    else:
        emit({{"id": 8, "method": "item/fileChange/requestApproval", "params": params}})
    error = {{"codexErrorInfo": "usageLimitExceeded"}}
    emit({{"method": "error", "params": {{**params, "error": error, "willRetry": False}}}})
    turn = {{"id": "live", "status": "failed", "error": error}}
    emit({{"method": "turn/completed", "params": {{**params, "turn": turn}}}})
""")
    backend.chmod(0o700)
    notes = []
    monkeypatch.setattr(local_server, "log_note", lambda _, text: notes.append(text))
    with local_server.native_server(
        str(backend), {"CODEX_HOME": str(tmp_path)}, observe_sessions=False, reuse_daemon=False,
    ) as (socket, bridge):
        with unix_connect(socket, uri="ws://localhost") as connection:
            connection.send(json.dumps({"id": 1, "method": "thread/resume", "params": {"threadId": "main"}}))
            messages = [json.loads(connection.recv(timeout=3)) for _ in range(6)]
            assert messages[2]["method"] == ("item/started" if kind == "mcp" else "item/fileChange/requestApproval")
            assert [m["method"] for m in messages[3:]] == ["warning", "error", "turn/completed"]
            assert "暂停自动轮换" in messages[3]["params"]["message"]
            assert messages[3]["params"]["message"] in notes
            connection.send(json.dumps({"id": 2, "method": "thread/read", "params": {"threadId": "main"}}))
            assert json.loads(connection.recv(timeout=3))["id"] == 2
            assert bridge.failures.empty()
    expected = ["thread/resume"]
    if kind == "mcp":
        expected.append("applied")
    assert trace.read_text().splitlines() == [*expected, "thread/read"]
