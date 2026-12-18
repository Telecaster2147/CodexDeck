"""App server transport and thread deletion notifications."""

from __future__ import annotations

import json
import os
import subprocess
import threading
from collections import deque
from pathlib import Path
from typing import Any

from .sessions_store import VERSION


class AppServerClient:
    """Minimal JSON-RPC client for official `codex app-server`.

    Uses raw unbuffered os.read() + explicit bytearray line buffer so select()
    never starves on lines already buffered in Python's TextIOWrapper, and
    drains stderr in a daemon thread so the 64 KB OS pipe buffer never deadlocks.
    """

    def __init__(self, codex_bin: Path, codex_home: Path, timeout: float = 30.0):
        self.codex_bin = codex_bin
        self.codex_home = codex_home
        self.timeout = timeout
        self.proc: subprocess.Popen[bytes] | None = None
        self._next_id = 1
        self._buf = bytearray()
        self._stderr_tail: deque[str] = deque(maxlen=200)
        self._stderr_thread: threading.Thread | None = None
        self.deleted_notifications: set[str] = set()

    def _drain_stderr(self, pipe) -> None:
        try:
            for raw in iter(pipe.readline, b""):
                text = raw.decode("utf-8", errors="replace").rstrip()
                if text:
                    self._stderr_tail.append(text)
        except OSError:
            pass

    def stderr_summary(self) -> str:
        return " | ".join(list(self._stderr_tail)[-5:])[:300]

    def __enter__(self) -> "AppServerClient":
        env = os.environ.copy()
        env["CODEX_HOME"] = str(self.codex_home)
        self._buf.clear()
        self._stderr_tail.clear()
        self.deleted_notifications.clear()
        self.proc = subprocess.Popen(
            [str(self.codex_bin), "app-server"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            env=env,
        )
        self._stderr_thread = threading.Thread(
            target=self._drain_stderr,
            args=(self.proc.stderr,),
            daemon=True,
        )
        self._stderr_thread.start()
        self._rpc(
            "initialize",
            {
                "clientInfo": {"name": "codex-sessions", "version": VERSION},
                "capabilities": {"experimentalApi": True},
            },
            req_id=0,
        )
        self._send({"method": "initialized"})
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self.proc is not None:
            try:
                if self.proc.stdin:
                    self.proc.stdin.close()
            except OSError:
                pass
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
            if self._stderr_thread is not None:
                self._stderr_thread.join(timeout=1.0)
                self._stderr_thread = None
            self.proc = None

    def _send(self, payload: dict[str, Any]) -> None:
        assert self.proc is not None and self.proc.stdin is not None
        data = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        self.proc.stdin.write(data)
        self.proc.stdin.flush()
