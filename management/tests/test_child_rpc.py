import json
import threading

import pytest

from codex_auto.child_rpc import ChildRPC


def test_loaded_pages_private_and_bounded():
    calls = []

    def send(raw):
        msg = json.loads(raw)
        calls.append(msg)
        assert msg["method"] == "thread/loaded/list"
        page = {"data": ["a"], "nextCursor": "next"} if len(calls) == 1 else {"data": ["b"]}
        assert channel.receive({"id": msg["id"], "result": page})

    channel = ChildRPC(threading.Lock(), threading.Event(), send)
    assert channel.loaded() == {"a", "b"}
    assert calls[1]["params"]["cursor"] == "next"
    assert not channel.receive({"id": "normal"})
    assert channel.receive({"id": calls[0]["id"], "result": {}})
    channel.stopped.set()
    with pytest.raises(TimeoutError):
        channel.request(3, "thread/read", {})
    assert len(calls) == 2
