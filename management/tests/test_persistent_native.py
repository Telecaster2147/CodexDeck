"""Opt-in native Persistent PTY test with a local model catalog and HTTP service."""

import fcntl
import json
import os
import pty
import select
import signal
import struct
import subprocess
import sys
import termios
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from persistent_driver import DRIVER

NATIVE = os.environ.get("CODEXDECK_TEST_TUI")

@pytest.mark.skipif(not NATIVE, reason="set CODEXDECK_TEST_TUI to a native Codex binary")
@pytest.mark.parametrize("previous_goal", [False, True])
def test_native_persistent_handoff(tmp_path, previous_goal):
    first, release, resumed, finish = (threading.Event() for _ in range(4))
    requests = []
    screen = bytearray()

    class Fixture(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            effort = (body.get("reasoning") or {}).get("effort")
            if effort == "disabled":
                requests.append(self.path)
            # Native uses "disabled" on the Responses wire for Persistent.
            if effort == "disabled" and not first.is_set():
                first.set()
                release.wait(15)
                self.send_response(429)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"error": {"type": "usage_limit_reached",
                    "resets_at": int(time.time()) + 120}}).encode())
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()

            def event(kind, **fields):
                line = json.dumps(dict(type=kind, **fields))
                self.wfile.write(f"event: {kind}\ndata: {line}\n\n".encode())
                self.wfile.flush()

            event("response.created", response={"id": "resp_fixture"})
            if effort == "disabled" and not resumed.is_set():
                resumed.set()
                finish.wait(20)
            event("response.output_item.done", item={
                "type": "message", "id": "msg_fixture", "role": "assistant",
                "content": [{"type": "output_text", "text": "ok"}],
            })
            event("response.completed", response={"id": "resp_fixture", "status": "completed"})

    http = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    catalog = tmp_path / "models.json"
    catalog.write_text(json.dumps({"models": [{
        "slug": "gpt-5.4", "display_name": "Fixture", "description": "Local test model",
        "default_reasoning_level": "low", "supported_reasoning_levels": [
            {"effort": effort, "description": effort} for effort in ("low", "persistent")
        ], "shell_type": "shell_command", "visibility": "list", "supported_in_api": True,
        "priority": 1, "support_verbosity": False, "base_instructions": "Test fixture",
        "truncation_policy": {"mode": "tokens", "limit": 10000},
        "context_window": 100000, "experimental_supported_tools": [],
    }]}))
    home = tmp_path / ".codex"
    for path in (home, tmp_path / ".multicodex/b"):
        path.mkdir(parents=True)
        (path / "config.toml").write_text(f'''model="gpt-5.4"
model_reasoning_effort="low"
model_catalog_json="{catalog}"
model_provider="fixture"
check_for_update_on_startup=false
[projects."{tmp_path}"]
trust_level="trusted"
[model_providers.fixture]
name="fixture"
base_url="http://127.0.0.1:{http.server_port}/{path.name}/v1"
wire_api="responses"
env_key="FIXTURE_KEY"
''')
        for folder in ("sessions", "archived_sessions"):
            if path == home:
                (path / folder).mkdir()
            else:
                (path / folder).symlink_to(home / folder)
    runtime = tmp_path / "run"
    runtime.mkdir(mode=0o700)
    temp = tmp_path / "tmp"
    temp.mkdir(mode=0o700)
    env = dict(HOME=str(tmp_path), CODEX_HOME=str(home), CODEX_AUTO_DIR=str(tmp_path / "state"),
               TMPDIR=str(temp), XDG_RUNTIME_DIR=str(runtime), FIXTURE_KEY="fixture",
               PATH="/usr/bin:/bin", TERM="xterm-256color", LANG="C.UTF-8",
               PYTHONPATH=os.pathsep.join(sys.path), HTTPS_PROXY="http://127.0.0.1:1",
               HTTP_PROXY="http://127.0.0.1:1", NO_PROXY="127.0.0.1,localhost")
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 140, 0, 0))
    proc = subprocess.Popen([sys.executable, "-c", DRIVER, NATIVE, str(int(previous_goal))], cwd=tmp_path, env=env,
                            stdin=slave, stdout=slave, stderr=slave, start_new_session=True)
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

    events_file = tmp_path / "events"

    def events():
        return events_file.read_text() if events_file.exists() else ""

    def wait_for(predicate, seconds=20):
        deadline = time.monotonic() + seconds
        while not predicate() and time.monotonic() < deadline and proc.poll() is None:
            pump(.1)
        assert predicate(), (events(), bytes(screen[-2500:]))

    def type_text(value, key):
        os.write(master, value)
        pump(.3)
        os.write(master, key)

    try:
        wait_for(lambda: b"state=idle:app=codex" in screen)
        pump(.5)
        type_text(b"/persistent", b"\r")
        wait_for(lambda: "settings persistent" in events())
        pump(.5)
        type_text(b"FIRST", b"\r")
        wait_for(first.is_set)
        # During a Persistent turn, native Tab steers the active turn.
        type_text(b"ALPHA", b"\t")
        wait_for(lambda: ' "ALPHA"' in events())
        os.write(master, b"DRAFT")
        pump(.35)
        release.set()
        wait_for(resumed.is_set, 30)
        pump(.8)
        screen.clear()
        fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", 43, 142, 0, 0))
        os.killpg(proc.pid, signal.SIGWINCH)
        pump(.7)
        assert b"DRAFT" in screen, bytes(screen[-2500:])
        # The Goal badge takes precedence over the Persistent timer.
        if previous_goal:
            assert b"Goal achieved" in screen and b"Fixture persistent" in screen
        else:
            assert b"Persistent" in screen
        assert ' "DRAFT"' not in events()
        finish.set()
        wait_for(lambda: " completed" in events())
        pump(.5)
        os.write(master, b"\r")
        wait_for(lambda: events().count(" completed") == 2)
        pump(1)
        lines = events().splitlines()
        failed = [line for line in lines if line.startswith("failed ")]
        assert len(failed) == 1 and failed[0].endswith("gpt-5.4 persistent"), lines
        thread = failed[0].split()[1]
        if previous_goal:
            assert f"goal {thread} complete" in lines, lines
        messages = [line.split(" ", 5) for line in lines if line.startswith((".codex ", "b "))]
        assert all(row[2] == thread for row in messages)
        assert [(name, method, json.loads(text)) for name, method, _, _, _, text in messages] == [
            (".codex", "turn/start", "FIRST"), (".codex", "turn/steer", "ALPHA"),
            ("b", "thread/resume", ""),
            ("b", "turn/start", "Continue the interrupted task from the saved conversation. "
                                "Check current state before repeating any actions."),
            ("b", "turn/start", "DRAFT"),
        ], messages
        assert all(row[3:5] == ["gpt-5.4", "persistent"] for row in messages if row[1] != "turn/steer")
        assert requests == ["/.codex/v1/responses", "/b/v1/responses", "/b/v1/responses"]
    finally:
        release.set()
        finish.set()
        proc.terminate()
        proc.wait(timeout=8)
        os.close(master)
        http.shutdown()
        http.server_close()
    assert not list(runtime.rglob("tui.sock"))
