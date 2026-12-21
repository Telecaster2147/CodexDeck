"""Opt-in native PTY test. No credentials, real Homes or external model service."""

import fcntl
import json
import os
import pty
import select
import signal
import sqlite3
import struct
import subprocess
import sys
import termios
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

NATIVE = os.environ.get("CODEXDECK_TEST_TUI")

# Observe only the synthetic inputs in this fixture. Inject failures on the
# real App Server's final turn events, after the history is durable.
DRIVER = """
import json
import sqlite3
import time
import sys
from pathlib import Path
from codex_auto import runner, local_server
from codex_auto.rotation import RotationState

def trace(*values):
    with open("events", "a") as stream:
        print(*values, file=stream, flush=True)

homes = [".codex", "b", "c"]
state = RotationState()
state.set_group("test", homes)
state.select("test")
turns = local_server.TurnEvents
old_client, old_server = turns.client, turns.server
remaining = int(sys.argv[2])

def client(self, msg):
    if (sys.argv[3] == "finished" and remaining == 2 and msg.get("method") == "turn/start"
            and self.active and msg["params"]["threadId"] == self.active[0]):
        stamp = int(time.time()*1000) - 60000
        with sqlite3.connect(Path(".codex/goals_1.sqlite")) as db:
            db.execute("INSERT OR IGNORE INTO thread_goals "
                       "(thread_id,goal_id,objective,status,created_at_ms,updated_at_ms) "
                       "VALUES (?, ?, ?, 'complete', ?, ?)",
                       (self.active[0], self.active[0], "Earlier work", stamp, stamp))
    if msg.get("method") == "thread/goal/set":
        trace("activate", msg["params"]["threadId"], msg["params"]["status"])
    if msg.get("method") in {"turn/start", "turn/steer"}:
        p = msg["params"]
        trace("input", p["threadId"], p["input"][0].get("text", "")[:16])
    return old_client(self, msg)

def server(self, msg, timestamp):
    global remaining
    if remaining and msg.get("method") == "turn/completed" and self.active:
        params = msg["params"]
        if params["threadId"] == self.active[0]:
            remaining -= 1
            trace("failed", self.active[0])
            if sys.argv[3] == "goal":
                stamp = int(time.time()*1000)
                with sqlite3.connect(Path(".codex/goals_1.sqlite")) as db:
                    db.execute("INSERT OR REPLACE INTO thread_goals "
                               "(thread_id,goal_id,objective,status,created_at_ms,updated_at_ms) "
                               "VALUES (?, ?, ?, 'usage_limited', ?, ?)",
                               (self.active[0], self.active[0], "Test recovery", stamp, stamp))
            params["turn"].update(status="failed", error={
                "message": "You've hit your usage limit. Try again in 2 minutes.",
                "codexErrorInfo": "usageLimitExceeded",
            })
            if remaining:
                msg = {"method": "error", "params": {
                    "threadId": self.active[0], "turnId": params["turn"]["id"],
                    "error": params["turn"]["error"], "willRetry": False,
                }}
    if self.active and msg.get("method") in ("turn/started", "turn/completed"):
        if msg["params"]["threadId"] == self.active[0]:
            trace(msg["method"], self.active[0])
    return old_server(self, msg, timestamp)

turns.client, turns.server = client, server
original = local_server.LocalServer.forward
def forward(self, *args):
    if self.rotate:
        trace("home", Path(self.env["CODEX_HOME"]).name)
    if self.reconnecting and sys.argv[3] == "reject":
        connection, receive, send, finish = args

        def reject(data):
            msg = json.loads(data)
            if msg.get("id") == self.goal.continue_id:
                # Make the native server reject this request before it starts work.
                msg["params"]["input"] = "invalid"
                data = json.dumps(msg).encode()
            send(data)

        args = connection, receive, reject, finish
    return original(self, *args)
local_server.LocalServer.forward = forward
sys.exit(runner.run_rotation(sys.argv[1], ["FIRST"], ".codex", "test"))
"""


@pytest.mark.skipif(not NATIVE, reason="set CODEXDECK_TEST_TUI to a native Codex binary")
@pytest.mark.parametrize("count,mode", [
    (0, "ordinary"), (1, "edit"), (3, "ordinary"), (3, "finished"), (3, "goal"), (1, "reject"),
])
def test_real_tab_handoff(tmp_path, count, mode):
    goal = mode == "goal"
    queue = (b"ALPHA", b"BETA", b"GAMMA")[:count]
    failures = 2 if count == 3 and not goal else 1
    draft_turn = threading.Event()
    resumed = threading.Event()
    finish = threading.Event()
    screen = bytearray()
    started, release = threading.Event(), threading.Event()

    class Fixture(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            first = not started.is_set()
            started.set()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()

            def event(kind, **fields):
                line = json.dumps(dict(type=kind, **fields))
                self.wfile.write(f"event: {kind}\ndata: {line}\n\n".encode())
                self.wfile.flush()

            event("response.created", response={"id": "resp_fixture"})
            if first:
                release.wait(15)
            elif queue and (tmp_path / "events").read_text().count("failed ") == failures:
                resumed.set()
                finish.wait(15)
                # An active Goal starts new turns continuously. Keep the next
                # automatic turn open so Enter cannot race a turn boundary.
                if goal and not draft_turn.is_set():
                    events = (tmp_path / "events").read_text()
                    if " GAMMA" in events and "turn/completed" in events.rsplit(" GAMMA", 1)[1]:
                        draft_turn.set()
                        for _ in range(100):
                            if " DRAFT" in (tmp_path / "events").read_text():
                                break
                            time.sleep(.05)
            time.sleep(.45)
            event("response.output_item.done", item={
                "type": "message", "id": "msg_fixture", "role": "assistant",
                "content": [{"type": "output_text", "text": "ok"}],
            })
            event("response.completed", response={"id": "resp_fixture", "status": "completed"})

    http = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    home = tmp_path / ".codex"
    for path in (home, tmp_path / ".multicodex/b", tmp_path / ".multicodex/c"):
        path.mkdir(parents=True)
        (path / "config.toml").write_text(f'''model="gpt-5.4"
model_provider="fixture"
check_for_update_on_startup=false
[projects."{tmp_path}"]
trust_level="trusted"
[model_providers.fixture]
name="fixture"
base_url="http://127.0.0.1:{http.server_port}/v1"
wire_api="responses"
env_key="FIXTURE_KEY"
''')
        if path == home:
            (path / "sessions").mkdir()
        else:
            (path / "sessions").symlink_to(home / "sessions")
    runtime = tmp_path / "run"
    runtime.mkdir(mode=0o700)
    env = dict(HOME=str(tmp_path), CODEX_HOME=str(home), CODEX_AUTO_DIR=str(tmp_path / "state"),
               TMPDIR=str(tmp_path), XDG_RUNTIME_DIR=str(runtime), FIXTURE_KEY="fixture",
               PATH="/usr/bin:/bin", TERM="xterm-256color", LANG="C.UTF-8",
               PYTHONPATH=os.pathsep.join(sys.path), HTTPS_PROXY="http://127.0.0.1:1",
               HTTP_PROXY="http://127.0.0.1:1", NO_PROXY="127.0.0.1,localhost")
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 140, 0, 0))
    proc = subprocess.Popen(
        [sys.executable, "-c", DRIVER, NATIVE, str(failures), mode],
        cwd=tmp_path, env=env, stdin=slave, stdout=slave, stderr=slave, start_new_session=True,
    )
    os.close(slave)

    def pump(seconds):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline and proc.poll() is None:
            if select.select([master], [], [], .03)[0]:
                try:
                    chunk = os.read(master, 65536)
                except OSError:
                    break
                screen.extend(chunk)
                if b"\x1b[6n" in chunk:
                    os.write(master, b"\x1b[1;1R")

    try:
        for _ in range(100):
            pump(.1)
            if started.is_set():
                break
        assert started.is_set()
        if queue:
            for text in queue:
                os.write(master, text)
                pump(.25)
                os.write(master, b"\t")
                pump(.3)
            if mode != "edit":
                os.write(master, b"DRAFT")
                pump(.35)
            db = home / "queue_1.sqlite"
            if db.exists():
                with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as c:
                    assert not c.execute("SELECT 1 FROM queued_items").fetchone()
        # Let the independent native title task finish before injecting a disconnect.
        for _ in range(50):
            if (home / "session_index.jsonl").exists():
                break
            pump(.1)
        screen.clear()
        release.set()
        if mode == "reject":
            for _ in range(100):
                pump(.1)
                if b"input is paused" in screen:
                    break
            pump(1.5)
            assert b"input is paused" in screen and b"ALPHA" in screen and b"DRAFT" in screen
            assert "ALPHA" not in (tmp_path / "events").read_text()
            return
        if queue:
            for _ in range(150):
                pump(.1)
                if resumed.is_set():
                    break
            assert resumed.is_set(), (tmp_path / "events").read_text()
            pump(.8)
            screen.clear()
            fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", 43, 142, 0, 0))
            os.killpg(proc.pid, signal.SIGWINCH)
            pump(.7)
            before = (tmp_path / "events").read_text()
            assert all(text.decode() not in before for text in (*queue, b"DRAFT")), before
            assert b"Queued follow-up inputs" in screen
            assert all(text in screen for text in queue), repr(screen[-1500:])
            if mode == "edit":
                # Shift+Left retrieves the native queue entry for editing.
                os.write(master, b"\x1b[1;2D")
                pump(.3)
                os.write(master, b"EDIT")
                pump(.3)
                os.write(master, b"\t")
                pump(.4)
                assert "ALPHA" not in (tmp_path / "events").read_text()
            else:
                assert b"DRAFT" in screen
            finish.set()
        for _ in range(250):
            pump(.1)
            expected_text = " " + queue[-1].decode() if queue else " continue"
            if expected_text in (tmp_path / "events").read_text():
                break
        if goal:
            for _ in range(80):
                pump(.1)
                if draft_turn.is_set():
                    break
            assert draft_turn.is_set()
            pump(.3)
        else:
            pump(2)
        if queue and mode != "edit":
            assert "DRAFT" not in (tmp_path / "events").read_text()
            os.write(master, b"\r")
            pump(2)
        lines = (tmp_path / "events").read_text().splitlines()
        thread = next(line.split()[1] for line in lines if line.startswith("failed "))
        for folder in ("b", "c") if failures == 2 else ("b",):
            index = tmp_path / ".multicodex" / folder / "session_index.jsonl"
            titles = [json.loads(line)["thread_name"] for line in index.read_text().splitlines()
                      if json.loads(line)["id"] == thread]
            assert titles == ["FIRST"]
            if mode == "finished":
                goals = index.with_name("goals_1.sqlite")
                with sqlite3.connect(goals.as_uri() + "?mode=ro", uri=True) as c:
                    assert c.execute("SELECT status FROM thread_goals WHERE thread_id=?",
                                     (thread,)).fetchone() == ("complete",)
        actual = [line.split(" ", 2)[2] for line in lines if line.startswith(f"input {thread} ")]
        expected = [] if goal else ["continue"] * failures
        if queue:
            queued = ["ALPHAEDIT"] if mode == "edit" else [text.decode() for text in (*queue, b"DRAFT")]
            expected.extend(queued)
            first = lines.index(f"input {thread} {queued[0]}")
            assert lines[:first].count(f"turn/completed {thread}") >= 2
            assert f"turn/started {thread}" in lines[lines.index(f"home {folder}"):first]
        assert lines.count(f"activate {thread} active") == int(goal)
        assert actual == ["FIRST", *expected], lines
        if goal:
            [rollout] = (home / "sessions").rglob(f"*{thread}.jsonl")
            durable = []
            for line in rollout.read_text().splitlines():
                record = json.loads(line)
                item = record.get("payload", {})
                if record["type"] == "response_item" and item.get("role") == "user":
                    durable.extend(part["text"] for part in item["content"]
                                   if part.get("text") in {"FIRST", *queued})
            assert durable == ["FIRST", *queued]
        assert len([s for s in lines if s.startswith("failed ")]) == failures
        assert [s for s in lines if s.startswith("home ")] == (
            ["home .codex", "home b", "home c"] if failures == 2 else ["home .codex", "home b"]
        )
    finally:
        finish.set()
        release.set()
        proc.terminate()
        proc.wait(timeout=8)
        os.close(master)
        http.shutdown()
        http.server_close()
    assert not list(runtime.rglob("tui.sock"))
