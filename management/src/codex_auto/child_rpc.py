"""Bounded handoff RPC over the original TUI transport, before its teardown."""

import json
import threading
import time
from uuid import uuid4


class ChildRPC:
    def __init__(self, lock, stopped, send):
        self.lock, self.stopped, self.send = lock, stopped, send
        self.prefix = f"auto-child-{uuid4()}-"
        self.response = None
        self.pending = None
        self.ready = threading.Event()
        self.deadline = 0.0

    def receive(self, message):
        # Called by the normal downstream reader under its forwarding lock.
        key = message.get("id")
        if not isinstance(key, str) or not key.startswith(self.prefix):
            return False
        if key == self.pending:
            self.response = message.get("result")
            self.ready.set()
        return True  # A late reply is still private to this bridge.

    def request(self, _number, method, params):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0 or not self.lock.acquire(timeout=min(remaining, 0.25)):
            raise TimeoutError
        try:
            if self.stopped.is_set():
                raise TimeoutError
            self.pending = self.prefix + str(uuid4())
            self.ready.clear()
            self.send(json.dumps({"id": self.pending, "method": method, "params": params}).encode())
        finally:
            self.lock.release()
        if not self.ready.wait(min(0.7, self.deadline - time.monotonic())):
            raise TimeoutError
        if not isinstance(self.response, dict):
            raise ValueError("handoff request rejected")
        return self.response

    def loaded(self):
        self.deadline = time.monotonic() + 5
        result = set()
        cursor = None
        for _ in range(4):
            page = self.request(0, "thread/loaded/list", {"limit": 100, "cursor": cursor})
            data = page.get("data")
            if not isinstance(data, list) or not all(isinstance(tid, str) for tid in data):
                raise ValueError("invalid loaded threads")
            result.update(data)
            cursor = page.get("nextCursor")
            if not cursor:
                break
        return result
