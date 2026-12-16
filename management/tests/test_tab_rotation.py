"""Opt-in native PTY test. No credentials, real Homes or external model service."""

import fcntl
import json
import os
import pty
import select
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
    if msg.get("method") == "turn/start":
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
            params["turn"].update(status="failed", error={
                "message": "You've hit your usage limit. Try again in 2 minutes.",
                "codexErrorInfo": "usageLimitExceeded",
            })
            if remaining:
                msg = {"method": "error", "params": {
                    "threadId": self.active[0], "turnId": params["turn"]["id"],
                    "error": params["turn"]["error"], "willRetry": False,
                }}
    return old_server(self, msg, timestamp)

turns.client, turns.server = client, server
original = local_server.LocalServer.forward
def forward(self, *args):
    if self.rotate:
        trace("home", Path(self.env["CODEX_HOME"]).name)
    return original(self, *args)
local_server.LocalServer.forward = forward
sys.exit(runner.run_rotation(sys.argv[1], ["FIRST"], ".codex", "test"))
"""


@pytest.mark.skipif(not NATIVE, reason="set CODEXDECK_TEST_TUI to a native Codex binary")
@pytest.mark.parametrize("queue", [True, False])
def test_real_tab_handoff(tmp_path, queue):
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
        [sys.executable, "-c", DRIVER, NATIVE, "2" if queue else "1"],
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
                if b"\x1b[6n" in chunk:
                    os.write(master, b"\x1b[1;1R")

    try:
        for _ in range(100):
            pump(.1)
            if started.is_set():
                break
        assert started.is_set()
        if queue:
            for text in (b"ALPHA", b"BETA", b"GAMMA"):
                os.write(master, text)
                pump(.25)
                os.write(master, b"\t")
                pump(.3)
            os.write(master, b"DRAFT")
            pump(.35)
            db = home / "queue_1.sqlite"
            if db.exists():
                with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as c:
                    assert not c.execute("SELECT 1 FROM queued_items").fetchone()
        release.set()
        for _ in range(250):
            pump(.1)
            expected_text = " GAMMA" if queue else " continue"
            if expected_text in (tmp_path / "events").read_text():
                break
        pump(2)
        if queue:
            assert "DRAFT" not in (tmp_path / "events").read_text()
            os.write(master, b"\r")
            pump(2)
        lines = (tmp_path / "events").read_text().splitlines()
        thread = next(line.split()[1] for line in lines if line.startswith("failed "))
        for folder in ("b", "c") if queue else ("b",):
            index = tmp_path / ".multicodex" / folder / "session_index.jsonl"
            titles = [json.loads(line)["thread_name"] for line in index.read_text().splitlines()
                      if json.loads(line)["id"] == thread]
            assert titles == ["FIRST"]
        actual = [line.split(" ", 2)[2] for line in lines if line.startswith(f"input {thread} ")]
        expected = ["ALPHA", "BETA", "GAMMA", "DRAFT"] if queue else ["continue"]
        assert actual == ["FIRST", *expected], lines
        assert len([s for s in lines if s.startswith("failed ")]) == (2 if queue else 1)
        assert [s for s in lines if s.startswith("home ")] == (
            ["home .codex", "home b", "home c"] if queue else ["home .codex", "home b"]
        )
    finally:
        release.set()
        proc.terminate()
        proc.wait(timeout=8)
        os.close(master)
        http.shutdown()
        http.server_close()
    assert not list(runtime.rglob("tui.sock"))
