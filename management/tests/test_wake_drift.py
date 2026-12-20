import threading
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from codex_auto import home_wake as wake
from codex_auto.rotation import RotationState

START = 1700000000


def snapshot(reset, used=0, week=25):
    return wake.Snapshot(wake.Window(used, reset), wake.Window(week, START + 86400),
                         False, False, True)


@pytest.mark.parametrize("queue,preflight,condition", [
    (59, 4, "success"), (60, 1, "success"), (180, 4, "success"),
    (600, 80, "success"), (150, 3, "fixed"), (150, 3, "used"),
    (150, 3, "identity"), (150, 3, "week"), (150, 3, "jump"),
    (150, 3, "reversed"), (150, 3, "pending"), (150, 3, "already"),
    (150, 3, "changed"), (150, 3, "before-send"), (150, 3, "busy"), (150, 3, "changed-before-send"),
    (150, 3, "removed"), (150, 3, "removed-before-send"),
    (150, 3, "weekly-only"), (150, 3, "weekly-only-before-send"),
])
def test_queued_full_window(tmp_path, monkeypatch, queue, preflight, condition):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".codex").mkdir()
    state = RotationState(tmp_path)
    group = "work" if condition.startswith("removed") else None
    if group:
        (tmp_path / ".multicodex" / "other").mkdir(parents=True)
        state.set_group(group, ["other"] if condition == "removed" else [".codex"])
    reset = START + 18000
    saved = {}
    entry = wake.save_snapshot(tmp_path, saved, ".codex", {}, "account", snapshot(reset),
                               START, wake_window=reset, quota_revision=0)
    if condition == "pending":
        entry["pending"] = START
    if condition == "already":
        entry["woken_window"] = reset
    if condition == "changed":
        state.mark_blocked(".codex", START + 500)
    clock = SimpleNamespace(now=START + queue)
    monkeypatch.setattr(wake, "time", SimpleNamespace(time=lambda: clock.now, monotonic=lambda: clock.now))
    monkeypatch.setattr(wake, "probe_connection", lambda *a, **kw: nullcontext(None))
    monkeypatch.setattr(wake, "temporary_runtime", lambda *a: nullcontext(str(tmp_path)))
    monkeypatch.setattr(wake, "codex_home_in_use", lambda *a, **kw: condition == "busy")
    monkeypatch.setattr(wake, "log_note", lambda *a: None)
    client = Mock()
    monkeypatch.setattr(wake, "WakeClient", lambda *a, **kw: client)
    client.request.return_value = {"thread": {"ephemeral": True, "id": "ephemeral"}}

    def observe():
        if client.snapshot.call_count == 2:
            clock.now += preflight
            if condition == "changed-before-send":
                RotationState(tmp_path).mark_blocked(".codex", START + 900)
            if condition == "removed-before-send":
                RotationState(tmp_path).set_group(group, ["other"])
        if condition == "weekly-only" or (
            condition == "weekly-only-before-send" and client.snapshot.call_count == 2
        ):
            weekly = wake.parse_snapshot({"rateLimits": {
                "primary": {"windowDurationMins": 10080, "usedPercent": 25, "resetsAt": START + 86400},
                "secondary": None,
            }})
            return "account", weekly
        offset = {"jump": 3600, "reversed": -120, "fixed": 0}.get(condition, clock.now - START)
        used = 1 if condition == "used" or (condition == "before-send" and client.snapshot.call_count == 2) else 0
        return ("other" if condition == "identity" else "account",
                snapshot(reset + offset, used=used, week=100 if condition == "week" else 25))

    client.snapshot.side_effect = observe
    events = []
    wake._check_home("fake", tmp_path, state, ".codex", saved, threading.Event(),
                     lambda status, reason: events.append((status, reason)), group=group)
    if condition in ("success", "fixed"):
        client.wake.assert_called_once()
        assert events[-1][0] == "confirmed"
        stored = wake.load_snapshots(tmp_path)[".codex"]
        assert stored["woken_window"] == stored["running_until"]
        assert stored["pending"] is None and "wake_window" not in stored
    else:
        client.wake.assert_not_called()
        assert events[-1][0] == "skipped"
        reasons = {
            "busy": "Home 有活跃客户端", "already": "本轮已确认唤醒",
            "used": "本轮 5h 已有用量", "week": "周额度已耗尽",
            "pending": "仍有唤醒待核", "changed-before-send": "发送前额度标记已更新",
            "changed": "排队期间额度标记已更新", "identity": "排队期间账号身份已变化",
            "before-send": "发送前额度窗口已改变",
            "weekly-only": "无 5h 额度窗口",
            "weekly-only-before-send": "发送前额度窗口已改变",
            "removed": "Home 已移出查询时的轮换组",
            "removed-before-send": "Home 已移出查询时的轮换组",
        }
        assert events[-1][1] == reasons.get(condition, "未确认新的满额 5h 窗口")


@pytest.mark.parametrize("repeat_after,seconds_per_home", [(0, 10), (20, 8), (59, 20)])
def test_serial_batch_keeps_all_full_candidates_but_never_resends(
    tmp_path, monkeypatch, repeat_after, seconds_per_home,
):
    monkeypatch.setenv("HOME", str(tmp_path))
    clock = SimpleNamespace(now=START)
    monkeypatch.setattr(wake, "time", SimpleNamespace(time=lambda: clock.now, monotonic=lambda: clock.now))
    monkeypatch.setattr(wake, "codex_home_in_use", lambda *a, **kw: False)
    monkeypatch.setattr(wake, "probe_connection", lambda binary, env, **kw: nullcontext(env["CODEX_HOME"]))
    monkeypatch.setattr(wake, "temporary_runtime", lambda *a: nullcontext(str(tmp_path)))
    monkeypatch.setattr(wake, "log_note", lambda *a: None)
    names = [f"sample{i}" for i in range(17)]
    saved, sent = {}, []
    for name in names:
        (tmp_path / ".multicodex" / name).mkdir(parents=True)
        previous = {"identity": name, "status": {"short": {"reset": START - 10}}}
        current = snapshot(START + 18000)
        candidate = wake.changed_full_window(previous, name, current, START)
        wake.save_snapshot(tmp_path, saved, name, previous, name, current, START,
                           wake_window=candidate, quota_revision=0)

    if repeat_after:
        # A read-only refresh immediately followed by Refresh and wake.
        clock.now += repeat_after
        for name in names:
            entry = saved[name]
            current = snapshot(clock.now + 18000)
            candidate = wake.changed_full_window(entry, name, current, clock.now)
            assert candidate is None
            wake.save_snapshot(tmp_path, saved, name, entry, name, current, clock.now,
                               wake_window=candidate, quota_revision=0)

            assert saved[name]["checked_at"] == clock.now
            assert saved[name]["wake_observed_at"] == START

    class Client:
        def __init__(self, home, stop):
            self.name = home.split("/")[-1]

        def initialize(self, home):
            assert self.name == home.name

        def snapshot(self):
            return self.name, snapshot(clock.now + 18000)

        def request(self, method, params):
            assert method == "thread/start" and params["ephemeral"]
            clock.now += 3
            return {"thread": {"id": self.name, "ephemeral": True}}

        def wake(self, tid, on_sent):
            sent.append(tid)
            on_sent()
            clock.now += seconds_per_home - 3

    monkeypatch.setattr(wake, "WakeClient", Client)
    wake.wake_quota("fake", tmp_path, names)
    assert sent == names
    for row in wake.load_snapshots(tmp_path).values():
        assert row.get("woken_window") and "wake_observed_at" not in row
    wake.wake_quota("fake", tmp_path, names)
    assert sent == names
