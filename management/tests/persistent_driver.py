"""Isolated native bridge recorder for Persistent integration tests."""

DRIVER = """
import json
import sqlite3
import sys
import time
from pathlib import Path
from codex_auto import runner, local_server
from codex_auto.rotation import RotationState

hot = sys.argv[3] == "1"
state = RotationState()
state.set_group("test", [".codex", "b", "c"] if hot else [".codex", "b"])
state.select("test")

def trace(*values):
    with open("events", "a") as stream:
        print(*values, file=stream, flush=True)

if sys.argv[4] == "1":
    from contextlib import contextmanager

    original_probe = local_server.probe_session
    timed_out = False

    @contextmanager
    def probe(binary, env, timeout, *, quiet=False):
        with original_probe(binary, env, timeout, quiet=quiet) as request:
            if not quiet or request is None or Path(env["CODEX_HOME"]).name != "b":
                yield request
                return

            def query(number, method, params):
                global timed_out
                if method == "model/list" and not timed_out:
                    timed_out = True
                    trace("catalog timeout")
                    raise TimeoutError()
                result = request(number, method, params)
                if method == "model/list" and result.get("data"):
                    trace("catalog recovered")
                return result

            yield query

    local_server.probe_session = probe

original = local_server.LocalServer.forward

def forward(self, connection, receive, send, finish):
    home = Path(self.env["CODEX_HOME"]).name

    def observe(data):
        msg = json.loads(data)
        method = msg.get("method")
        params = msg.get("params", {})
        if method in {"turn/start", "turn/steer", "thread/resume", "thread/goal/set"}:
            text = next(iter(params.get("input", [])), {}).get("text", "")
            if not text.startswith("Generate a concise, single-line task title"):
                effort = params.get("effort", (params.get("config") or {}).get("model_reasoning_effort"))
                if text == "FIRST" and sys.argv[2] == "1":
                    tid = params["threadId"]
                    stamp = int(time.time()*1000) - 60000
                    with sqlite3.connect(Path(".codex/goals_1.sqlite")) as db:
                        db.execute("INSERT INTO thread_goals "
                                   "(thread_id,goal_id,objective,status,created_at_ms,updated_at_ms) "
                                   "VALUES (?, ?, ?, 'complete', ?, ?)",
                                   (tid, tid, "Previous goal", stamp, stamp))
                trace(home, method, params["threadId"], params.get("model"), effort, json.dumps(text))
        send(data)

    return original(self, connection, receive, observe, finish)

local_server.LocalServer.forward = forward
turns = local_server.TurnEvents
original_server = turns.server

def server(self, message, timestamp):
    failure = original_server(self, message, timestamp)
    method = message.get("method")
    params = message.get("params", {})
    if self.active and params.get("threadId") == self.active[0]:
        if method == "thread/settings/updated":
            trace("settings", params["threadSettings"].get("effort"))
        elif method == "turn/completed":
            trace(method, params["turn"]["id"], params["turn"]["status"])
    goal = (message.get("result") or {}).get("goal")
    if goal and str(message.get("id")).startswith("codex-auto-reconnect-"):
        trace("goal", goal["threadId"], goal["status"])
    if failure:
        trace("failed", failure.thread_id, failure.model, failure.effort)
    return failure

turns.server = server
if hot:
    sys.exit(runner.main(["--auto-codex-bin", sys.argv[1]]))
sys.exit(runner.run_rotation(sys.argv[1], [], ".codex", "test"))
"""
