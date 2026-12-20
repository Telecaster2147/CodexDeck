"""Isolated native bridge recorder for Persistent integration tests."""

DRIVER = """
import json
import sys
from pathlib import Path
from codex_auto import runner, local_server
from codex_auto.rotation import RotationState

state = RotationState()
state.set_group("test", [".codex", "b"])
state.select("test")

def trace(*values):
    with open("events", "a") as stream:
        print(*values, file=stream, flush=True)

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
    if failure:
        trace("failed", failure.thread_id, failure.model, failure.effort)
    return failure

turns.server = server
sys.exit(runner.run_rotation(sys.argv[1], [], ".codex", "test"))
"""
