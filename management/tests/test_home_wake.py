import fcntl
import json
import sys
import threading
import time
from hashlib import sha256

import pytest

from codex_auto import home_wake, runner
from codex_auto.rotation import RotationState
from codex_auto.storage import write_auto_config


@pytest.mark.parametrize("lost_ack", [False, True])
@pytest.mark.parametrize("future_reset", [False, True])
def test_background_worker_sends_hi_only_when_ready(tmp_path, monkeypatch, lost_ack, future_reset):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_AUTO_DIR", str(tmp_path))
    if lost_ack:
        monkeypatch.setenv("FIXTURE_LOST_WAKE_ACK", "1")
    else:
        monkeypatch.delenv("FIXTURE_LOST_WAKE_ACK", raising=False)
    for name in (".codex", *[f".multicodex/{name}" for name in "bcdef"]):
        (tmp_path / name).mkdir(parents=True)
    state = RotationState(tmp_path)
    now = int(time.time())
    monkeypatch.setenv("FIXTURE_QUOTA_TIME", str(now))
    state.mark_blocked("b", now + 1800)
    state.mark_blocked("c", now + 1800)
    cache = tmp_path / "home-wake.json"
    if future_reset:
        monkeypatch.setenv("FIXTURE_FUTURE_RESET", "1")
        write_auto_config(
            cache,
            {
                "b": {
                    "identity": sha256(b"b").hexdigest(),
                    "checked_at": now,
                    "running_until": now + 18000,
                    "wake_window": now + 18000,
                },
            },
        )
    binary = tmp_path / "native-fixture"
    binary.write_text(
        f"#!{sys.executable}\n"
        + r"""
import json, os, sys
from pathlib import Path

home = Path(os.environ["CODEX_HOME"])
name = home.name
trace = home / "trace.jsonl"
now = int(os.environ["FIXTURE_QUOTA_TIME"])
lost_ack = os.environ.get("FIXTURE_LOST_WAKE_ACK") == "1"
future_reset = os.environ.get("FIXTURE_FUTURE_RESET") == "1"
woken = not lost_ack and trace.exists() and '"turn/start"' in trace.read_text()
for line in sys.stdin:
    message = json.loads(line)
    method = message["method"]
    with trace.open("a") as f:
        f.write(json.dumps(message) + "\n")
    if "id" not in message:
        continue
    if method == "initialize":
        result = {"codexHome": str(home)}
    elif method == "account/rateLimits/read":
        primary = {"windowDurationMins": 300, "usedPercent": 0, "resetsAt": None}
        if name == "d" or woken:
            primary.update(usedPercent=1, resetsAt=now + 18000)
        if name == "b" and future_reset:
            primary.update(usedPercent=0, resetsAt=now + 18000)
        if name == "e":
            primary.pop("resetsAt")
        week = {"windowDurationMins": 10080, "usedPercent": 5, "resetsAt": now + 86400}
        if name == "c":
            week["usedPercent"] = 100
        result = {"accountId": name, "rateLimits": {
            "primary": primary, "secondary": week, "planType": "prolite" if woken else "plus",
        }}
        if name == "f":
            result["rateLimits"]["rateLimitReachedType"] = "workspace_owner_credits_depleted"
    elif method == "thread/start":
        assert message["params"]["ephemeral"] is True
        result = {"thread": {"id": "temporary", "ephemeral": True}}
    elif method == "turn/start":
        assert message["params"] == {"threadId": "temporary", "input": [{"type": "text", "text": "hi"}]}
        if lost_ack:
            break
        woken = True
        turn = {"id": "wake", "status": "completed"}
        print(json.dumps({"method": "turn/completed", "params": {"threadId": "temporary", "turn": turn}}), flush=True)
        result = {"turn": turn}
    else:
        raise AssertionError(method)
    print(json.dumps({"id": message["id"], "result": result}), flush=True)
"""
    )
    binary.chmod(0o700)
    names = [".codex", "b", "c", "d", "e", "f"]
    workers = [home_wake.schedule_wake(str(binary), tmp_path, names[1:]) for _ in range(2)]
    try:
        assert all(worker.wait(timeout=8) == 0 for worker in workers)
    finally:
        for worker in workers:
            if worker.poll() is None:
                worker.terminate()
                worker.wait(timeout=8)
    assert not (tmp_path / ".codex" / "trace.jsonl").exists()
    persisted = RotationState(tmp_path)
    assert "b" not in persisted.blocked
    assert persisted.blocked["c"] >= now + 86400
    assert "f" in persisted.blocked and persisted.blocked["f"] is None
    saved = json.loads(cache.read_bytes())["b"]
    if lost_ack:
        assert saved["pending"] >= now
        assert saved["running_until"] == (now + 18000 if future_reset else None)
    else:
        assert saved["running_until"] >= now + 18000
        assert saved["woken_window"] == saved["running_until"]
    assert "wake_window" not in saved
    assert saved["status"]["plan_type"] == ("plus" if lost_ack else "prolite")
    for name in names[1:]:
        trace = tmp_path / ".multicodex" / name / "trace.jsonl"
        methods = [json.loads(line)["method"] for line in trace.read_text().splitlines()]
        assert methods.count("turn/start") == (1 if name == "b" else 0)
        assert "thread/resume" not in methods


def test_two_rotation_windows_can_open_with_the_old_global_lock_held(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".multicodex" / "b").mkdir(parents=True)
    state = RotationState(tmp_path)
    state.set_group("both", [".codex", "b"])
    monkeypatch.setattr(runner, "RotationState", lambda: RotationState(tmp_path))
    barrier = threading.Barrier(2, timeout=3)
    outcomes = []

    def fake_session(binary, args, home, **kwargs):
        barrier.wait()
        return 0, None

    monkeypatch.setattr(runner, "_run_session", fake_session)
    with (tmp_path / "home-run.lock").open("a") as old_lock:
        fcntl.flock(old_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        windows = [
            threading.Thread(
                target=lambda: outcomes.append(runner.run_rotation("/native", [], ".codex", "both"))
            ),
            threading.Thread(
                target=lambda: outcomes.append(runner.run_rotation("/native", [], "b", "both"))
            ),
        ]
        for window in windows:
            window.start()
        for window in windows:
            window.join(4)
    assert outcomes == [0, 0]
