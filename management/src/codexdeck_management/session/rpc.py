"""App server transport and thread deletion notifications."""

from __future__ import annotations

import json
import os
import select
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

from .. import __version__ as VERSION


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

    def _readline_with_deadline(self, deadline: float, method: str) -> str:
        assert self.proc is not None and self.proc.stdout is not None
        fd = self.proc.stdout.fileno()
        while True:
            nl = self._buf.find(b"\n")
            if nl != -1:
                raw_line = bytes(self._buf[:nl])
                del self._buf[: nl + 1]
                return raw_line.decode("utf-8", errors="replace").strip()

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                tail = self.stderr_summary()
                raise TimeoutError(
                    f"codex app-server RPC '{method}' 超时（>{self.timeout:.0f}s）"
                    + (f"；stderr: {tail}" if tail else "")
                )

            ready, _, _ = select.select([fd], [], [], min(remaining, 0.25))
            if not ready:
                if self.proc.poll() is not None:
                    raise RuntimeError(
                        f"codex app-server 提前退出（code={self.proc.returncode}）：{self.stderr_summary()}"
                    )
                continue

            chunk = os.read(fd, 65536)
            if not chunk:
                raise RuntimeError(
                    f"codex app-server stdout 关闭：{self.stderr_summary()}"
                )
            self._buf.extend(chunk)

    def _record_notification(self, msg: dict[str, Any]) -> None:
        if msg.get("method") == "thread/deleted":
            params = msg.get("params")
            if isinstance(params, dict):
                tid = params.get("threadId")
                if isinstance(tid, str) and tid:
                    self.deleted_notifications.add(tid)

    def drain_notifications(self, wait_seconds: float = 0.0) -> None:
        """Consume any buffered or ready stdout notification lines (e.g. thread/deleted)."""
        if self.proc is None or self.proc.stdout is None:
            return
        fd = self.proc.stdout.fileno()
        first_wait = max(0.0, wait_seconds)
        while True:
            while True:
                nl = self._buf.find(b"\n")
                if nl == -1:
                    break
                raw_line = bytes(self._buf[:nl])
                del self._buf[: nl + 1]
                text = raw_line.decode("utf-8", errors="replace").strip()
                if not text:
                    continue
                try:
                    msg = json.loads(text)
                except json.JSONDecodeError:
                    continue
                if isinstance(msg, dict) and "id" not in msg:
                    self._record_notification(msg)

            ready, _, _ = select.select([fd], [], [], first_wait)
            first_wait = 0.0
            if not ready:
                break
            try:
                chunk = os.read(fd, 65536)
            except OSError:
                break
            if not chunk:
                break
            self._buf.extend(chunk)

    def _rpc(self, method: str, params: dict[str, Any], req_id: int | None = None) -> Any:
        if req_id is None:
            req_id = self._next_id
            self._next_id += 1
        self._send({"id": req_id, "method": method, "params": params})

        deadline = time.monotonic() + self.timeout
        while True:
            line = self._readline_with_deadline(deadline, method)
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(msg, dict):
                continue
            if msg.get("id") == req_id:
                if "error" in msg and msg["error"] is not None:
                    err_obj = msg["error"]
                    raise RuntimeError(
                        f"RPC {method} 失败：{err_obj.get('message', err_obj)}"
                    )
                return msg.get("result")
            self._record_notification(msg)

    def delete_thread(self, thread_id: str) -> Any:
        return self._rpc("thread/delete", {"threadId": thread_id})
