"""Forward one native TUI connection to its private native app-server."""

from __future__ import annotations

import errno
import json
import os
import select
import signal
import socket
import sqlite3
import stat
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Generator
from contextlib import closing, contextmanager, suppress
from dataclasses import replace
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from queue import SimpleQueue
from typing import BinaryIO
from uuid import UUID, uuid4

from websockets.exceptions import ConnectionClosed, WebSocketException
from websockets.sync.client import ClientConnection, unix_connect
from websockets.sync.server import ServerConnection, unix_serve

from .child_activity import ChildActivity
from .child_review import review_now
from .child_rpc import ChildRPC
from .constants import SESSIONS_MODULE
from .goal_handoff import RunningGoal
from .handoff import Handoff
from .quota_events import QuotaFailure, TurnEvents, read_exit_quota, status_reset
from .rotation_window import RotationWindow, supports_input_recovery
from .runtime import temporary_runtime
from .storage import log_note

_MAX_MESSAGE = 128 * 1024 * 1024
_CONTROL_SOCKET = Path("app-server-control/app-server-control.sock")


def _daemon_socket_root() -> Path:
    return Path("/tmp").resolve() / f"codex-daemon-{os.getuid()}"


def _local_daemon_socket(home: Path) -> Path | None:
    """Follow only Codex's host-local daemon alias, never an arbitrary forwarded socket."""
    alias = home / _CONTROL_SOCKET
    try:
        target = alias.readlink()
        root = _daemon_socket_root()
        digest = sha256(os.fsencode(alias.parent.resolve() / alias.name)).hexdigest()
        if target != root / digest:
            return None
        info = root.lstat()
        if info.st_uid != os.getuid() or not stat.S_ISDIR(info.st_mode):
            return None
        if stat.S_IMODE(info.st_mode) != 0o700:
            return None
        node = target.lstat()
        if node.st_uid == os.getuid() and stat.S_ISSOCK(node.st_mode):
            return target
    except OSError:
        return None
    return None


def ensure_local_daemon(binary: str, env: dict[str, str]) -> None:
    """Reuse an existing daemon, but only start a persistent service on explicit opt-in."""
    if env.get("CODEX_AUTO_PERSIST_DAEMON") != "1":
        return
    home = Path(env["CODEX_HOME"])
    if _local_daemon_socket(home) is not None:
        return
    try:
        # Let the native daemon manager coordinate concurrent starts. A failed
        # startup leaves the existing private stdio path available.
        started = subprocess.run(
            [binary, "app-server", "daemon", "start"],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=12,
            check=False,
        )
        if started.returncode and _local_daemon_socket(home) is None:
            log_note(home, "原生 daemon 启动失败，使用私有 app-server")
    except (OSError, subprocess.TimeoutExpired):
        log_note(home, "原生 daemon 启动未完成，尝试使用现有后端")


def _decode(data: bytes | str) -> dict:
    try:
        value = json.loads(data)
    except (ValueError, UnicodeError):
        return {}
    return value if isinstance(value, dict) else {}


class ResumeGoal:
    """Resume a quota-limited Goal or continue a confirmed interrupted turn."""

    def __init__(self, thread_id: str | None, interrupted_turn: str | None = None):
        self.thread_id = thread_id
        self.interrupted_turn = interrupted_turn
        self.pause_check: Callable[[], bool] | None = None
        self.pending_pause: dict | None = None
        self.resume_id: int | str | None = None
        self.lookup_id: int | str | None = None
        self.resumed = False
        self.rejected = False
        self.idle = False
        self.reconnect_id = f"codex-auto-reconnect-{uuid4()}"
        self.request_id = f"codex-auto-goal-{uuid4()}"
        self.history_id = f"codex-auto-history-{uuid4()}"
        self.continue_id = f"codex-auto-continue-{uuid4()}"
        self.original: dict | None = None
        self.reminder_id = f"codex-auto-subagent-reminder-{uuid4()}"
        self.reminder_thread: str | None = None
        self.reminder_turn: str | None = None
        self.handoff_summary = ""
        self.continuation_accepted = False
        self.followup_id: int | str | None = None
        self.expected_continue_turn: str | None = None

    def _activate(self, thread_id: str, message: dict):
        self.thread_id = None
        self.original = message
        self.reminder_thread = thread_id
        return None, {
            "id": self.request_id,
            "method": "thread/goal/set",
            "params": {"threadId": thread_id, "status": "active"},
        }

    def subagent_reminder(self) -> dict | None:
        if not (self.continuation_accepted and self.reminder_thread and self.reminder_turn):
            return None
        thread_id, self.reminder_thread = self.reminder_thread, None
        if not self.handoff_summary:
            return None
        return {
            "id": self.reminder_id,
            "method": "turn/steer",
            "params": {
                "threadId": thread_id,
                "expectedTurnId": self.reminder_turn,
                "input": [{
                    "type": "text",
                    "text": self.handoff_summary,
                }],
            },
        }

    def client(self, message: dict) -> None:
        params = message.get("params")
        method = message.get("method")
        if self.reminder_thread is not None and method in {
            "thread/start", "thread/resume", "thread/fork",
            "thread/goal/set", "thread/goal/clear", "turn/start", "turn/steer", "turn/interrupt",
        }:
            if method in {"thread/start", "thread/resume", "thread/fork"} or (
                isinstance(params, dict) and params.get("threadId") == self.reminder_thread
            ):
                self.reminder_thread = None
        if self.thread_id is None or not isinstance(params, dict):
            return
        if params.get("threadId") != self.thread_id:
            if method in {"thread/start", "thread/resume", "thread/fork"} and self.resumed:
                self.thread_id = None
            return
        if method == "thread/resume" and not self.resumed:
            self.resume_id = message.get("id")
            self.rejected = False
        elif method == "thread/goal/get" and self.resumed and self.lookup_id is None:
            self.lookup_id = message.get("id")
        elif method in {
            "thread/goal/set",
            "thread/goal/clear",
            "turn/start",
            "turn/steer",
            "turn/interrupt",
        }:
            self.thread_id = None

    def reconnect_lookup(self, active: str | None) -> dict | None:
        """A transport reconnect may omit the usual startup Goal read."""
        if (not self.thread_id or active != self.thread_id or not self.resumed
                or not self.idle or self.lookup_id is not None or self.pending_pause):
            return None
        self.lookup_id = self.reconnect_id
        return {"id": self.reconnect_id, "method": "thread/goal/get",
                "params": {"threadId": active}}

    def server(self, message: dict) -> tuple[dict | None, dict | None]:
        response_id = message.get("id")
        if response_id == self.reminder_id:
            return None, None
        followup = self.followup_id is not None and response_id == self.followup_id
        if response_id == self.continue_id or followup:
            self.followup_id = None
            result = message.get("result")
            turn = result.get("turn") if isinstance(result, dict) else None
            turn_id = turn.get("id") if isinstance(turn, dict) else None
            if not isinstance(turn_id, str) or self.reminder_turn not in (None, turn_id):
                self.reminder_thread = None
            else:
                self.continuation_accepted = True
                self.expected_continue_turn = turn_id
            return message if followup else None, self.subagent_reminder()
        if response_id == self.request_id and self.original is not None:
            original, self.original = self.original, None
            result = message.get("result")
            goal = result.get("goal") if isinstance(result, dict) else None
            if (
                isinstance(goal, dict)
                and goal.get("threadId") == original["result"]["goal"]["threadId"]
                and goal.get("status") == "active"
            ):
                self.continuation_accepted = True
                return (
                    {**original, "result": {**original["result"], "goal": goal}},
                    self.subagent_reminder(),
                )
            self.reminder_thread = None
            return original, None
        if response_id == self.history_id:
            paused, self.pending_pause = self.pending_pause, None
            thread_id, self.thread_id = self.thread_id, None
            result = message.get("result")
            turns = result.get("data") if isinstance(result, dict) else None
            latest = turns[0] if isinstance(turns, list) and turns else None
            if (
                thread_id is not None
                and self.idle
                and isinstance(latest, dict)
                and latest.get("id") == self.interrupted_turn
                and latest.get("status") in {"failed", "interrupted", "completed"}
            ):
                if paused is not None:
                    if self.pause_check and self.pause_check():
                        return self._activate(thread_id, paused)
                    return paused, None
                self.reminder_thread = thread_id
                return None, {
                    "id": self.continue_id,
                    "method": "turn/start",
                    "params": {
                        "threadId": thread_id,
                        "input": [{"type": "text", "text": "continue"}],
                    },
                }
            return paused, None
        params = message.get("params")
        if (
            self.reminder_thread is not None
            and isinstance(params, dict)
            and params.get("threadId") == self.reminder_thread
        ):
            turn = params.get("turn")
            turn_id = turn.get("id") if isinstance(turn, dict) else None
            if isinstance(turn_id, str) and self.expected_continue_turn in (None, turn_id):
                if message.get("method") == "turn/started":
                    self.reminder_turn = turn_id
                    return message, self.subagent_reminder()
                if message.get("method") == "turn/completed" and self.reminder_turn == turn_id:
                    self.reminder_thread = None
        if (
            self.resumed
            and self.thread_id is not None
            and isinstance(params, dict)
            and params.get("threadId") == self.thread_id
        ):
            status = params.get("status")
            if message.get("method") == "turn/started" or (
                message.get("method") == "thread/status/changed"
                and isinstance(status, dict)
                and status.get("type") == "active"
            ):
                self.thread_id = None
        if self.thread_id is None or response_id is None:
            return message, None
        result = message.get("result")
        if response_id == self.resume_id:
            self.resume_id = None
            thread = result.get("thread") if isinstance(result, dict) else None
            self.resumed = isinstance(thread, dict) and thread.get("id") == self.thread_id
            self.rejected = not self.resumed
            status = thread.get("status") if self.resumed else None
            self.idle = isinstance(status, dict) and status.get("type") == "idle"
        if not isinstance(result, dict):
            return message, None
        if response_id != self.lookup_id:
            return message, None
        goal = result.get("goal")
        thread_id = self.thread_id
        if isinstance(goal, dict) and goal.get("threadId") == thread_id:
            if goal.get("status") == "usageLimited":
                return self._activate(thread_id, message)
            if goal.get("status") == "paused" and self.pause_check and self.pause_check():
                self.pending_pause = message
        if (
            self.interrupted_turn
            and self.idle
            and (
                self.pending_pause is not None
                or ("goal" in result and goal is None)
                or (
                    isinstance(goal, dict)
                    and goal.get("threadId") == thread_id
                    and goal.get("status") == "complete"
                )
            )
        ):
            self.lookup_id = None
            return None if self.pending_pause else message, {
                "id": self.history_id,
                "method": "thread/turns/list",
                "params": {"threadId": thread_id, "limit": 1, "sortDirection": "desc"},
            }
        self.thread_id = None
        return message, None


def _trust_check_cwd(message: dict) -> Path | None:
    request_id = message.get("id")
    params = message.get("params")
    if (
        message.get("method") == "config/read"
        and isinstance(request_id, str)
        and request_id.startswith("tui-project-trust-read-")
        and isinstance(params, dict)
        and params.get("includeLayers") is True
        and isinstance(params.get("cwd"), str)
    ):
        cwd = Path(params["cwd"])
        if cwd.is_absolute():
            return cwd
    return None


def record_goal_clear(home: Path, thread_id: str) -> bool:
    """Share the confirmed clear with Homes using the same session library."""
    try:
        name = str(UUID(thread_id))
        directory = home / "sessions" / ".codex-auto-goal-clears"
        directory.mkdir(mode=0o700, exist_ok=True)
        with os.fdopen(os.open(directory / name, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW,
                               0o600), "ab") as stream:
            stream.write(f"{time.time_ns() // 1_000_000}\n".encode("ascii"))
    except (OSError, ValueError) as error:
        log_note(home, f"无法保存 Goal 清除记录：{error}")
        return False
    return True


def apply_resume_model(message: dict, thread_id: str | None, model: tuple[str, str | None]) -> bool:
    params = message.get("params")
    if (
        message.get("method") != "thread/resume" or not isinstance(params, dict)
        or params.get("threadId") != thread_id
    ):
        return False
    params["model"], effort = model
    if effort is not None:
        params["config"] = {**(params.get("config") or {}), "model_reasoning_effort": effort}
    return True


def _limited_goal(home: Path, thread_id: str, started_ns: int) -> bool:
    """Only a fresh, persisted failure of this window's Goal can trigger recovery."""
    db = home / "goals_1.sqlite"
    if not db.is_file():
        return False
    try:
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=0.1)) as conn:
            row = conn.execute(
                "SELECT status, updated_at_ms FROM thread_goals WHERE thread_id=?", (thread_id,)
            ).fetchone()
            return bool(row and row[0] == "usage_limited" and row[1] >= started_ns // 1_000_000)
    except sqlite3.Error:
        return False


def _pipe_chunks(pipe: BinaryIO, cancelled: threading.Event) -> Generator[bytes]:
    fd = pipe.fileno()
    os.set_blocking(fd, False)
    poller = select.poll()
    poller.register(fd, select.POLLIN)
    while not cancelled.is_set():
        if poller.poll(100):
            chunk = pipe.read(65536)
            if chunk == b"":
                return
            if chunk is not None:
                yield chunk


def _pipe_lines(pipe: BinaryIO, cancelled: threading.Event) -> Generator[bytes]:
    pending = bytearray()
    for chunk in _pipe_chunks(pipe, cancelled):
        pending.extend(chunk)
        consumed = 0
        while (end := pending.find(b"\n", consumed)) >= 0:
            yield bytes(pending[consumed:end + 1])
            consumed = end + 1
        del pending[:consumed]
        if len(pending) > _MAX_MESSAGE:
            break
    if pending:
        yield bytes(pending)


def _stop_stdio(process: subprocess.Popen[bytes]) -> None:
    # Keep the launcher PID reserved until all group signals are finished.
    # The leader may have exited before its own group releases the pipes.
    for grace in (2.0, 0.5):
        deadline = time.monotonic() + grace
        while time.monotonic() < deadline:
            if os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT):
                break
            time.sleep(0.025)
        else:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGTERM)
            continue
        break
    with suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)
    with suppress(subprocess.TimeoutExpired):
        process.wait(timeout=0.5)


class LocalServer:
    def __init__(
        self,
        binary: str,
        env: dict[str, str],
        resume_goal: str | None = None,
        *,
        interrupted_turn: str | None = None,
        rotate: bool = True,
        reuse_daemon: bool = True,
        quiet: bool = False,
        before_trust_check: Callable[[Path], None] | None = None,
        before_resume: Callable[[str], tuple[str, str | None] | None] | None = None,
        on_thread_opened: Callable[[], None] | None = None,
        resume_model: tuple[str, str | None] | None = None,
    ):
        self.binary = binary
        self.env = env
        self.handoff: Handoff | None = None
        self.child_channel: ChildRPC | None = None
        self.activity = ChildActivity()
        self.goal = ResumeGoal(resume_goal, interrupted_turn)
        self.rotate = rotate
        self.daemon_socket = (
            _local_daemon_socket(Path(env["CODEX_HOME"]))
            if reuse_daemon and env.get("CODEX_HOME")
            else None
        )
        self.daemon_connected = False
        self.quiet = quiet
        self.before_trust_check = before_trust_check
        self.before_resume = before_resume
        self.on_thread_opened = on_thread_opened
        self.resume_thread = resume_goal
        self.resume_model = resume_model
        self.failures: SimpleQueue[QuotaFailure] = SimpleQueue()
        self.last_events: TurnEvents | None = None
        self.last_started_ns = 0
        self.lock = threading.Lock()
        self.backend_lock = threading.Lock()
        self.connection: ServerConnection | None = None
        self.upstream: ClientConnection | None = None
        self.closed = False
        self.recoverable = False
        self.reconnecting = False

    def __call__(self, connection: ServerConnection) -> None:
        # The native resume picker closes its connection and opens a new one.
        # Finish the old stdio server before initializing the next one.
        with self.backend_lock:
            with self.lock:
                closed = self.closed
                if not closed:
                    self.connection = connection
            if closed:
                connection.close()
                return
            try:
                with self.backend() as (receive, send, finish):
                    self.forward(connection, receive, send, finish)
            except (OSError, WebSocketException):
                connection.close(1011, "Codex app-server connection failed")
            finally:
                with self.lock:
                    self.connection = None

    @contextmanager
    def backend(
        self,
    ) -> Generator[
        tuple[Callable[[], bytes | str], Callable[[bytes], None], Callable[[], None]]
    ]:
        if self.daemon_socket is not None:
            with self.connect_daemon() as upstream:
                if upstream is not None:
                    with self.lock:
                        if self.closed:
                            raise OSError("Codex app-server bridge closed")
                        self.upstream = upstream
                    try:
                        yield (
                            upstream.recv, lambda data: upstream.send(data, text=True), upstream.close
                        )
                    finally:
                        with self.lock:
                            self.upstream = None
                    return

        process = subprocess.Popen(
            [self.binary, "app-server", "--stdio"],
            env=self.env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL if self.quiet else subprocess.PIPE,
            start_new_session=True,
            bufsize=0,
        )
        pipe_in, pipe_out = process.stdin, process.stdout
        assert pipe_in is not None and pipe_out is not None
        cancelled = threading.Event()
        os.set_blocking(pipe_in.fileno(), False)

        def send(data: bytes) -> None:
            remaining = memoryview(data.replace(b"\n", b" ").replace(b"\r", b" ") + b"\n")
            deadline = time.monotonic() + 2
            while remaining and not pipe_in.closed:
                if time.monotonic() >= deadline:
                    raise TimeoutError("app-server did not read stdin")
                try:
                    count = pipe_in.write(remaining)
                except ValueError as error:
                    raise BrokenPipeError from error
                if count:
                    remaining = remaining[count:]
                else:
                    time.sleep(0.025)

        def finish() -> None:
            if cancelled.is_set():
                return
            try:
                pipe_in.close()
                _stop_stdio(process)
            finally:
                cancelled.set()

        diagnostics: deque[bytes] = deque(maxlen=8)

        def drain_stderr() -> None:
            assert process.stderr is not None
            with suppress(OSError, ValueError):
                diagnostics.extend(_pipe_chunks(process.stderr, cancelled))

        reader = None
        if process.stderr is not None:
            reader = threading.Thread(target=drain_stderr, daemon=True)
            reader.start()
        output = _pipe_lines(pipe_out, cancelled)
        try:
            yield lambda: next(output, b""), send, finish
        finally:
            finish()
            pipe_out.close()
            if reader is not None:
                reader.join(timeout=0.2)
                assert process.stderr is not None
                process.stderr.close()
                detail = b"".join(diagnostics.copy()).decode("utf-8", errors="replace")
                lines = [line.strip() for line in detail.splitlines() if line.strip()]
                if lines:
                    home = Path(self.env.get("CODEX_HOME") or Path.home() / ".codex")
                    log_note(home, "app-server stderr: " + " | ".join(lines[-12:])[-4000:])

    @contextmanager
    def connect_daemon(self) -> Generator[ClientConnection | None]:
        endpoint = self.daemon_socket
        assert endpoint is not None
        home = Path(self.env["CODEX_HOME"])
        for attempt in range(2):
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as transport:
                transport.settimeout(2)
                try:
                    transport.connect(os.fspath(endpoint))
                except OSError as error:
                    if self.daemon_connected or error.errno not in {errno.ECONNREFUSED, errno.ENOENT}:
                        raise
                else:
                    # A successful kernel connection pins the daemon even if the
                    # protocol handshake fails or the picker later reconnects.
                    self.daemon_connected = True
                    self.daemon_socket = endpoint
                    transport.settimeout(None)
                    with unix_connect(
                        sock=transport, uri="ws://localhost", open_timeout=5,
                        close_timeout=1, max_size=_MAX_MESSAGE,
                    ) as upstream:
                        yield upstream
                    return
            if attempt == 0:
                time.sleep(0.1)
                if (candidate := _local_daemon_socket(home)) is not None:
                    endpoint = candidate
        # Neither attempt found a listener. Keep the private backend for all
        # connections in this window, including a subsequent picker reconnect.
        self.daemon_socket = None
        log_note(home, "原生 daemon 无监听，使用私有 app-server")
        yield None

    def collect_children(self, failure: QuotaFailure) -> QuotaFailure:
        home = Path(self.env["CODEX_HOME"])
        record = review_now(home, failure.thread_id, self.child_channel, self.activity)
        return replace(failure, children=record)

    def sync_cleared_goal(self, thread_id: str) -> None:
        home = Path(self.env["CODEX_HOME"])
        if not record_goal_clear(home, thread_id):
            return
        try:
            result = subprocess.run(
                [
                    sys.executable, "-m", SESSIONS_MODULE, "--codex-home", str(home),
                    "sync-goal", thread_id, "--clear-shared",
                ],
                env=self.env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                timeout=10,
            )
            if result.returncode:
                log_note(home, f"Goal 清除待同步：{thread_id} · {' '.join(result.stderr.splitlines())}")
        except (OSError, subprocess.TimeoutExpired) as error:
            log_note(home, f"Goal 清除待同步：{thread_id} · {error}")

    def forward(
        self,
        connection: ServerConnection,
        receive: Callable[[], bytes | str],
        send: Callable[[bytes], None],
        finish: Callable[[], None],
    ) -> None:
        started_ns = time.time_ns()

        def logged_failure(thread_id: str, turn_id: str):
            return read_exit_quota(
                Path(self.env["CODEX_HOME"]), started_ns, thread_id=thread_id, turn_id=turn_id,
            )

        events = TurnEvents(
            observe_only=not self.rotate,
            logged_failure=logged_failure if self.rotate and self.env.get("CODEX_HOME") else None,
        )
        running_goal = RunningGoal(Path(self.env.get("CODEX_HOME") or Path.home() / ".codex"))
        self.last_events = events
        self.last_started_ns = started_ns
        lock = threading.Lock()

        stopped = threading.Event()
        channel = self.child_channel = ChildRPC(lock, stopped, send)
        status_id = f"codex-auto-status-{uuid4()}"
        pending: QuotaFailure | None = None
        goal_clears: dict[int | str, str] = {}
        thread_open_requests: set[int | str] = set()

        def finish_status(result: object = None) -> None:
            nonlocal pending
            with lock:
                failure, pending = pending, None
            if failure is not None:
                reset = status_reset(result, time.time(), workspace=failure.workspace)
                self.failures.put(replace(failure, until=reset))

        def resume_if_quiet() -> None:
            # Native follow-ups take precedence. A real turn/start cancels
            # ResumeGoal under this same lock, even while the read is in flight.
            if stopped.wait(1.5):
                return
            with lock:
                if stopped.is_set() or self.closed or events.rotating or events.running_turn:
                    return
                request = self.goal.reconnect_lookup(events.active[0] if events.active else None)
                if request:
                    with suppress(OSError, WebSocketException):
                        send(json.dumps(request).encode())

        def downstream() -> None:
            nonlocal pending
            timer = None
            try:
                while line := receive():
                    if len(line) > _MAX_MESSAGE:
                        connection.close(1009, "message too large")
                        return
                    message = _decode(line)
                    if message.get("id") == status_id:
                        finish_status(message.get("result"))
                        continue
                    with lock:
                        if channel.receive(message):
                            continue
                        if self.rotate:
                            params = message.get("params")
                            if (message.get("method") == "turn/started" and events.active
                                    and isinstance(params, dict) and params.get("threadId") == events.active[0]):
                                self.activity.start_main_turn()
                            self.activity.observe(message)
                        request_id = message.get("id")
                        if (request_id == self.goal.reminder_id and "error" in message
                                and self.env.get("CODEX_HOME")):
                            log_note(Path(self.env["CODEX_HOME"]), "子代理首次交接提示未被当前回合接受")
                        if (self.handoff and isinstance(request_id, str)
                                and request_id in self.handoff.ids):
                            self.handoff.ids.discard(request_id)
                            if "error" in message:
                                log_note(self.handoff.target, "子代理恢复提示未被当前回合接受")
                            continue
                        if isinstance(request_id, (str, int)) and ("result" in message or "error" in message):
                            cleared = goal_clears.pop(request_id, None)
                            result = message.get("result")
                            if request_id in thread_open_requests:
                                thread_open_requests.discard(request_id)
                                thread = result.get("thread") if isinstance(result, dict) else None
                                if (
                                    self.on_thread_opened is not None
                                    and isinstance(thread, dict)
                                    and thread.get("id")
                                    and (not self.reconnecting or thread["id"] == self.resume_thread)
                                ):
                                    callback, self.on_thread_opened = self.on_thread_opened, None
                                    callback()
                            if cleared and isinstance(result, dict) and result.get("cleared") is True:
                                self.sync_cleared_goal(cleared)
                        previous_thread = events.active
                        failure = events.server(message, datetime.now())
                        if self.rotate:
                            running_goal.observe(events, message)
                            if failure:
                                failure = replace(failure, pause=running_goal.proof(
                                    failure.thread_id, failure.interrupted_turn,
                                ))
                        if self.rotate and self.env.get("CODEX_HOME") and events.active:
                            if previous_thread != events.active or failure:
                                action = "触发轮换" if failure else "绑定主会话"
                                log_note(Path(self.env["CODEX_HOME"]), f"{action} · 会话={events.active[0]}")
                        was_resumed = self.goal.resumed
                        reply, request = self.goal.server(message)
                        if self.reconnecting and self.goal.resumed and not was_resumed:
                            threading.Thread(target=resume_if_quiet, daemon=True).start()
                        if self.reconnecting and self.goal.rejected:
                            continue
                        if self.resume_thread and self.env.get("CODEX_HOME"):
                            home = Path(self.env["CODEX_HOME"])
                            if self.goal.resumed and not was_resumed:
                                log_note(home, f"自动续接已打开原会话 · 会话={self.resume_thread}")
                            if request and not events.rotating:
                                log_note(home, f"自动续接发出 {request['method']} · 会话={self.resume_thread}")
                        if request and not events.rotating:
                            if request["id"] != self.goal.reminder_id:
                                events.client(request)
                            send(json.dumps(request).encode())
                        elif request and reply is None:
                            reply = message
                    if reply is not None and reply.get("id") == self.goal.reconnect_id:
                        reply = None
                    if failure and self.rotate and failure.until is None:
                        with lock:
                            pending = failure
                            send(
                                json.dumps(
                                    {
                                        "id": status_id,
                                        "method": "account/rateLimits/read",
                                        "params": {},
                                    }
                                ).encode()
                            )
                        timer = threading.Timer(5, finish_status)
                        timer.daemon = True
                        timer.start()
                    elif failure:
                        self.failures.put(failure)
                    # The wrapper is handling this quota stop. Keep the native TUI
                    # from opening a recovery prompt while the wrapper reads status.
                    if not self.rotate or not (events.withhold or (events.rotating and self.recoverable)):
                        try:
                            if reply is message:
                                connection.send(line.strip(), text=True)
                            elif reply is not None:
                                connection.send(json.dumps(reply))
                        except ConnectionClosed:
                            # Drain queued quota events even if the TUI has exited.
                            continue
            except (OSError, ConnectionClosed):
                pass
            finally:
                if timer is not None:
                    timer.cancel()
                finish_status()
                connection.close()

        def watch_quota() -> None:
            home = Path(self.env["CODEX_HOME"])
            while not stopped.wait(2):
                with lock:
                    if events.rotating:
                        return
                    active = events.active
                    turn = events.running_turn
                    goal = events.goal_thread
                    if active is None or (not turn and goal != active[0]):
                        continue
                limited = goal == active[0] and _limited_goal(home, active[0], started_ns)
                observed = logged_failure(active[0], turn) if turn else None
                if not limited and observed is None:
                    continue
                with lock:
                    if (
                        stopped.is_set() or events.rotating or events.active != active
                        or events.running_turn != turn or events.goal_thread != goal
                        or (turn is not None and events.user_interrupt == turn)
                    ):
                        continue
                    if observed is None and not _limited_goal(home, active[0], started_ns):
                        continue
                    events.rotating = True
                    self.failures.put(QuotaFailure(
                        *active, observed.until if observed else None,
                        workspace=bool(observed and observed.workspace),
                        interrupted_turn=turn, pause=running_goal.proof(active[0], turn),
                        model=events.model, effort=events.effort,
                    ))
                    source = "回合日志" if observed else "Goal 数据库"
                    log_note(home, f"{source}确认额度耗尽 · 会话={active[0]} 回合={turn}")
                    return

        def watch_children(handoff: Handoff) -> None:
            # Do not block quota monitoring or hold the transport lock across SQLite work.
            while not stopped.wait(6) and time.monotonic() < handoff.deadline:
                with lock:
                    turn = self.goal.reminder_turn
                    if not self.goal.continuation_accepted or not turn:
                        continue
                    if (events.rotating or not events.active or events.active[0] != handoff.parent
                            or events.running_turn != turn or events.user_interrupt == turn):
                        return
                request = handoff.poll(turn)
                if request is not None:
                    with lock:
                        if (stopped.is_set() or events.rotating or not events.active
                                or events.active[0] != handoff.parent
                                or events.running_turn != turn or events.user_interrupt == turn):
                            return
                        try:
                            send(json.dumps(request).encode())
                        except (OSError, ConnectionClosed):
                            return

        if self.rotate and self.handoff is not None:
            threading.Thread(target=watch_children, args=(self.handoff,), daemon=True).start()
        watcher = None
        if self.rotate and self.env.get("CODEX_HOME"):
            watcher = threading.Thread(target=watch_quota, daemon=True)
            watcher.start()
        reader = threading.Thread(target=downstream, daemon=True)
        reader.start()
        try:
            for message in connection:
                data = message.encode() if isinstance(message, str) else message
                decoded = _decode(message)
                if decoded.get("method") == "initialize":
                    self.recoverable = supports_input_recovery(decoded.get("params"))
                if (
                    self.before_trust_check is not None
                    and (cwd := _trust_check_cwd(decoded)) is not None
                ):
                    self.before_trust_check(cwd)
                if decoded.get("method") in {"thread/start", "thread/resume", "thread/fork"}:
                    self.before_trust_check = None
                if self.before_resume is not None and decoded.get("method") == "thread/resume":
                    params = decoded.get("params")
                    thread_id = params.get("threadId") if isinstance(params, dict) else None
                    if isinstance(thread_id, str) and thread_id:
                        if selection := self.before_resume(thread_id):
                            apply_resume_model(decoded, thread_id, selection)
                            data = json.dumps(decoded).encode()
                with lock:
                    if self.closed:
                        break
                    if events.rotating and self.rotate and self.recoverable:
                        continue
                    method, request_id = decoded.get("method"), decoded.get("id")
                    if (
                        self.on_thread_opened is not None
                        and method in {"thread/start", "thread/resume", "thread/fork"}
                        and isinstance(request_id, (str, int))
                    ):
                        thread_open_requests.add(request_id)
                    if method == "thread/goal/clear":
                        params = decoded.get("params")
                        if isinstance(params, dict) and isinstance(request_id, (str, int)):
                            thread_id = params.get("threadId")
                            if isinstance(thread_id, str):
                                goal_clears[request_id] = thread_id
                    if self.resume_model and apply_resume_model(
                        decoded, self.resume_thread, self.resume_model
                    ):
                        self.resume_model = None
                        data = json.dumps(decoded).encode()
                    running_goal.client(decoded)
                    events.client(decoded)
                    goal = self.goal
                    queued_followup = (
                        self.reconnecting and goal.resumed and goal.thread_id is not None
                        and method == "turn/start" and isinstance(decoded.get("params"), dict)
                        and decoded["params"].get("threadId") == goal.thread_id
                        and isinstance(request_id, (str, int))
                    )
                    goal.client(decoded)
                    if queued_followup and goal.handoff_summary:
                        # Native queued input replaces synthetic continue. Keep
                        # the same receipt check for the child handoff reminder.
                        goal.reminder_thread = self.resume_thread
                        goal.followup_id = request_id
                    send(data)
        except (OSError, ConnectionClosed):
            pass
        finally:
            stopped.set()
            finish()
            if watcher is not None:
                watcher.join(timeout=0.2)
            reader.join(timeout=0.5)
            if reader.is_alive() or (watcher is not None and watcher.is_alive()):
                self.close()

    def close(self) -> None:
        with self.lock:
            self.closed = True
            connections = self.connection, self.upstream
        for connection in connections:
            if connection is not None:
                with suppress(OSError):
                    connection.socket.shutdown(socket.SHUT_RDWR)


class _SocketDirectory:
    def __init__(self, directory: Path):
        self.fd = None
        self.socket = directory / "tui.sock"
        if len(os.fsencode(self.socket)) >= 108:
            self.fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
            self.socket = Path(f"/proc/{os.getpid()}/fd/{self.fd}/tui.sock")

    def close(self) -> None:
        if self.fd is not None:
            os.close(self.fd)


@contextmanager
def native_server(
    binary: str,
    env: dict[str, str],
    *,
    resume_goal: str | None = None,
    interrupted_turn: str | None = None,
    rotate: bool = True,
    reuse_daemon: bool = True,
    quiet: bool = False,
    window: RotationWindow | None = None,
    before_trust_check: Callable[[Path], None] | None = None,
    before_resume: Callable[[str], tuple[str, str | None] | None] | None = None,
    on_thread_opened: Callable[[], None] | None = None,
    resume_model: tuple[str, str | None] | None = None,
) -> Generator[tuple[Path, LocalServer]]:
    home = Path(env.get("CODEX_HOME") or Path.home() / ".codex")
    bridge = LocalServer(
        binary,
        env,
        resume_goal,
        interrupted_turn=interrupted_turn,
        rotate=rotate,
        reuse_daemon=reuse_daemon,
        quiet=quiet,
        before_trust_check=before_trust_check,
        before_resume=before_resume,
        on_thread_opened=on_thread_opened,
        resume_model=resume_model,
    )
    if window is not None:
        bridge.reconnecting = window.process is not None
        with window.attach(_serve_window, home, bridge) as pair:
            yield pair
    else:
        with _serve_window(home, bridge) as socket:
            yield socket, bridge


@contextmanager
def _serve_window(home, bridge):
    with temporary_runtime(".ca-", home) as directory, closing(
        _SocketDirectory(Path(directory)),
    ) as location:
        socket = location.socket
        server = unix_serve(bridge, socket, max_size=_MAX_MESSAGE, open_timeout=2, close_timeout=1)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield socket
        finally:
            # Library shutdown joins handlers, including callbacks we cannot cancel.
            shutdown = threading.Thread(target=server.shutdown, daemon=True)
            shutdown.start()
            shutdown.join(timeout=3.5)
            if isinstance(bridge, LocalServer):
                bridge.close()
            worker.join(timeout=0.5)


@contextmanager
def probe_connection(
    binary: str, env: dict[str, str], *, reuse_daemon: bool = True, quiet: bool = False
) -> Generator[ClientConnection]:
    with (
        native_server(binary, env, rotate=False, reuse_daemon=reuse_daemon, quiet=quiet) as (
            socket,
            _,
        ),
        unix_connect(
            socket, uri="ws://localhost", open_timeout=5, close_timeout=1, max_size=_MAX_MESSAGE
        ) as conn,
    ):
        yield conn


@contextmanager
def probe_session(
    binary: str, env: dict[str, str], timeout: float, *, quiet: bool = False
) -> Generator[Callable[[int, str, dict], dict] | None]:
    with probe_connection(binary, env, quiet=quiet) as conn:

        def request(number: int, method: str, params: dict) -> dict:
            conn.send(json.dumps({"id": number, "method": method, "params": params}))
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                message = _decode(conn.recv(timeout=max(0, deadline - time.monotonic())))
                if message.get("id") == number:
                    result = message.get("result")
                    return result if isinstance(result, dict) else {}
            return {}

        initialized = request(
            1,
            "initialize",
            {"clientInfo": {"name": "codex-auto", "version": "1"}},
        )
        if initialized.get("codexHome") != env["CODEX_HOME"]:
            yield None
            return
        conn.send('{"method":"initialized"}')
        yield request


def can_resume(binary: str, env: dict[str, str], failure: QuotaFailure) -> bool:
    """Verify the thread is readable without attaching it or starting Goal work."""
    try:
        with probe_session(binary, env, 12) as request:
            if request is not None:
                result = request(
                    2, "thread/read", {"threadId": failure.thread_id, "includeTurns": False}
                )
                thread = result.get("thread")
                return isinstance(thread, dict) and thread.get("id") == failure.thread_id
    except (OSError, WebSocketException):
        pass
    return False


def supports_resume_model(binary: str, env: dict[str, str], model: str, effort: str | None) -> bool:
    """Reject an unavailable selection only when the target catalog confirms it."""
    try:
        with probe_session(binary, env, 5, quiet=True) as request:
            if request is None:
                return True
            params: dict = {"limit": 100, "includeHidden": True}
            for number in range(2, 12):
                result = request(number, "model/list", params)
                catalog = result.get("data")
                if not isinstance(catalog, list) or not catalog:
                    return True
                for item in catalog:
                    if not isinstance(item, dict) or item.get("model") != model:
                        continue
                    efforts = item.get("supportedReasoningEfforts")
                    return effort is None or not isinstance(efforts, list) or any(
                        isinstance(option, dict) and option.get("reasoningEffort") == effort
                        for option in efforts
                    )
                cursor = result.get("nextCursor")
                if not cursor:
                    return False
                params["cursor"] = cursor
    except (OSError, WebSocketException):
        pass
    return True


def read_status_reset(binary: str, env: dict[str, str], *, workspace: bool = True) -> int | None:
    """Read a confirmed quota failure's reset using the native status RPC."""
    try:
        with probe_session(binary, env, 5) as request:
            if request is not None:
                return status_reset(
                    request(2, "account/rateLimits/read", {}), time.time(), workspace=workspace
                )
    except (OSError, WebSocketException):
        pass
    return None
