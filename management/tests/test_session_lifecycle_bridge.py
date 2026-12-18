"""Native mutation acknowledgements and first-page session visibility."""

import json
import sys
from unittest.mock import Mock, call

from websockets.sync.client import unix_connect

from codex_auto import session_sync
from codex_auto.lifecycle import SessionLifecycle
from codex_auto.local_server import native_server


def test_lifecycle_correlates_successes_and_native_notifications(tmp_path, monkeypatch):
    notify = Mock()
    monkeypatch.setattr(session_sync, "notify", notify)
    deleted = Mock()
    monkeypatch.setattr(session_sync, "deleted", deleted)
    observer = SessionLifecycle(tmp_path)
    for i, method in enumerate(("thread/start", "thread/fork", "thread/name/set", "thread/archive",
                                "thread/unarchive", "thread/delete", "thread/delete", "thread/read")):
        observer.request({"id": i, "method": method, "params": {"threadId": "original"}})
    observer.receive({"id": 1, "result": {"thread": {"id": "forked"}}})
    observer.receive({"id": 0, "result": {"thread": {"id": "new"}}})
    for i in range(2, 6):
        observer.receive({"id": i, "result": {}})
    observer.receive({"id": 6, "error": {"code": -1}})
    observer.receive({"id": 7, "result": {}})
    observer.receive({"id": 6, "result": {}})  # no longer pending
    observer.receive({"method": "thread/deleted", "params": {"threadId": "cascade"}})
    observer.receive({"method": "thread/started", "params": {"thread": {"id": "spawned"}}})
    observer.receive({"method": "turn/completed", "params": {"threadId": "new"}})
    assert deleted.call_args_list == [call(tmp_path, "original"), call(tmp_path, "cascade")]
    assert notify.call_args_list == [call(tmp_path, thread) for thread in (
        "forked", "new", *(["original"] * 3), "spawned", "new",
    )]


def test_bridge_refreshes_each_first_page_after_prior_native_mutations(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    trace = []
    monkeypatch.setattr(session_sync, "notify", lambda home, thread: trace.append(thread))
    monkeypatch.setattr(session_sync, "refresh", lambda home: trace.append("refresh"))
    backend = tmp_path / "native"
    backend.write_text(
        f"#!{sys.executable}\n"
        "import json, sys, time\n"
        "for line in sys.stdin:\n"
        "    req = json.loads(line)\n"
        "    if req['method'] == 'thread/archive': time.sleep(0.05)\n"
        "    print(json.dumps({'id': req['id'], 'result': req}), flush=True)\n"
    )
    backend.chmod(0o700)
    with native_server(str(backend), {"CODEX_HOME": str(tmp_path)}, rotate=False) as (sock, _):
        with unix_connect(sock, uri="ws://localhost") as conn:
            requests = [
                {"id": 1, "method": "thread/archive", "params": {"threadId": "archived"}},
                {"id": 2, "method": "thread/list", "params": {"limit": 7}},
                {"id": 3, "method": "thread/list", "params": {"cursor": "opaque", "limit": 7}},
                {"id": 4, "method": "thread/list", "params": {"archived": True}},
            ]
            for request in requests:
                conn.send(json.dumps(request))
            for request in requests:
                assert json.loads(conn.recv(timeout=3)) == {"id": request["id"], "result": request}
    assert trace == ["archived", "refresh", "refresh"]
