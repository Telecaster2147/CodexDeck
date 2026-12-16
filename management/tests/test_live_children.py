import sys
from unittest.mock import Mock

import pytest
from test_late_handoff import tree as tree

from codex_auto import runner, storage


@pytest.mark.parametrize("case", ["active", "stale", "awaiting", "delivered", "unreachable"])
def test_handoff_uses_original_connection_before_frontend_exit(tree, tmp_path, monkeypatch, case):
    source, _, parent, child, leaf, turn = tree
    turn(source, "latest", "inProgress", None, ordinal=2)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PYTHONPATH", ":".join(sys.path))
    monkeypatch.setenv("TEST_PARENT", parent)
    monkeypatch.setenv("TEST_CHILD", child)
    monkeypatch.setenv("TEST_LEAF", leaf)
    monkeypatch.setenv("TEST_CASE", case)
    monkeypatch.setattr(storage, "AUTO_DIR", tmp_path)
    monkeypatch.setattr(runner, "ensure_local_daemon", Mock())
    monkeypatch.setattr(runner, "deduplicate_installs", Mock())
    native = tmp_path / "native"
    native.write_text(f"#!{sys.executable}\n" + """
import json, sys, os
from pathlib import Path
home = Path(os.environ["CODEX_HOME"])
parent, child, leaf, case = (os.environ["TEST_" + key] for key in ("PARENT","CHILD","LEAF","CASE"))
if sys.argv[1] == "--remote":
    from websockets.sync.client import unix_connect
    with unix_connect(sys.argv[2].removeprefix("unix://")) as client:
        client.send(json.dumps({"id": 1, "method": "thread/resume", "params": {"threadId": parent}}))
        for raw in client:
            if str(json.loads(raw).get("id")).startswith("auto-child-"):
                (home/"leak").touch()
    sys.exit(0)
def send(**message):
    print(json.dumps(message), flush=True)
def notify(method, **params):
    send(method=method, params=params)
stopped = False
with (home/"log").open("a") as log:
    for raw in sys.stdin:
        msg = json.loads(raw)
        method = msg["method"]
        print(method, file=log, flush=True)
        if method == "thread/resume":
            send(id=1,result={"thread":{"id":parent,"cwd":str(home)}})
            notify("turn/started", threadId=parent, turn={"id":"quota"})
            if case in ("delivered", "unreachable"):
                item = dict(type="collabAgentToolCall", senderThreadId=child, receiverThreadIds=[leaf],
                            status="completed", id="spawn", tool="spawnAgent")
                notify("item/completed", threadId=child, item=item)
                notify("turn/started", threadId=leaf, turn={"id":"latest"})
                if case == "delivered":
                    item.update(id="wait",tool="wait")
                    notify("item/started", threadId=child, item=item)
                    notify("turn/completed", threadId=leaf, turn={"id":"latest", "status":"completed"})
                    item.update(agentsStates={leaf:{"status":"completed"}})
                    notify("item/completed", threadId=child, item=item)
            notify("error",threadId=parent,turnId="quota",willRetry=False,
                   error={"codexErrorInfo":"usageLimitExceeded","message":"Try again in 2 minutes."})
            continue
        if method == "thread/loaded/list":
            if case == "unreachable":
                continue
            result = {"data": [] if case == "stale" else [leaf]}
        elif method == "thread/read":
            result = {"thread":{"id":leaf,"parentThreadId":child,"path":str(home/"sessions"/leaf),
                        "status":{"type":"active","activeFlags":["waitingOnApproval"] if case=="awaiting" else []}}}
        elif method == "thread/turns/list":
            result = {"data":[{"id":"latest","status":"interrupted" if stopped else "inProgress"}]}
        elif method == "turn/interrupt":
            assert msg["params"] == {"threadId":leaf,"turnId":"latest"}
            stopped = True
            result = {}
        else:
            result = {}
        send(id=msg["id"], result=result)
    print("closed",file=log)
""")
    native.chmod(0o700)
    code, failure = runner._run_session(str(native), [], source)
    assert code == runner.EXHAUSTED
    calls = (source / "log").read_text().splitlines()
    assert calls.count("thread/resume") == 1 and calls[-1] == "closed"
    assert not (source / "leak").exists()
    assert calls.count("turn/interrupt") == int(case == "active")
    if case in {"stale", "delivered"}:
        assert failure.children.text == ""
    elif case == "active":
        assert f"已中断：{leaf}" in failure.children.text
    else:
        assert f"未确认停止：{leaf}" in failure.children.text
