import os
import signal
import subprocess
import sys
import time
from hashlib import sha256
from pathlib import Path

import pytest

from codex_auto import quota, runner, show
from codex_auto.home_wake import (
    Snapshot,
    Window,
    changed_full_window,
    parse_snapshot,
    publish_status,
)
from codex_auto.rotation import RotationState
from codex_auto.storage import write_auto_config


@pytest.mark.parametrize(
    "delta, used, weekly_used, identity, expected",
    [
        (3600, 0, 25, "account", 3600),
        (59, 0, 25, "account", None),
        (0, 0, 25, "account", None),
        (-3600, 0, 25, "account", None),
        (3600, 1, 25, "account", None),
        (3600, 0, 100, "account", None),
        (3600, 0, 25, "different", None),
    ],
)
def test_new_full_window_requires_forward_change_and_available_quota(
    delta, used, weekly_used, identity, expected
):
    old_reset = 10000
    entry = {"identity": "account", "status": {"short": {"reset": old_reset}}}
    snapshot = Snapshot(
        Window(used, old_reset + delta),
        Window(weekly_used, 20000),
        False,
        False,
        True,
    )
    assert changed_full_window(entry, identity, snapshot, 5000) == (
        old_reset + expected if expected is not None else None
    )


def test_quota_refresh_reports_only_changed_markers(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / ".multicodex" / "fresh"))
    monkeypatch.setenv("CODEX_ACCESS_TOKEN", "unused-override")
    monkeypatch.setattr(quota, "AUTO_DIR", tmp_path)
    monkeypatch.setattr(show, "RotationState", lambda: RotationState(tmp_path))
    monkeypatch.setattr("codex_auto.storage.AUTO_DIR", tmp_path)
    now = int(time.time())
    names = ["fresh", "moved", "unknown", "clear", "denied", "broken", "workspace", "green"]
    (tmp_path / ".codex").mkdir()
    for name in names:
        (tmp_path / ".multicodex" / name).mkdir(parents=True)
    state = RotationState(tmp_path)
    state.set_group("group", [".codex", "fresh"])
    state.select("group")
    state.mark_blocked(".codex", now + 1800)
    state.mark_blocked("moved", now + 3600)
    state.mark_blocked("unknown", None)
    state.mark_blocked("broken", now + 3600)
    state.mark_blocked("workspace", None)
    write_auto_config(
        tmp_path / "home-wake.json",
        {
            "clear": {"checked_at": now, "running_until": now + 1800},
            "broken": {"checked_at": now, "status": {"plan_type": "promax"}},
            "green": {
                "identity": sha256(b"green").hexdigest(),
                "status": {"short": {"used": 27, "reset": now - 60}},
            },
        },
    )

    binary = tmp_path / "fixture"
    binary.write_text(
        f"#!{sys.executable}\n"
        + r"""
import json, os, sys, time
from pathlib import Path
home = Path(os.environ["CODEX_HOME"])
assert "CODEX_ACCESS_TOKEN" not in os.environ
now = int(time.time())
pending = []
for line in sys.stdin:
    request = json.loads(line)
    method = request["method"]
    pending.append(method)
    if method == "initialize":
        result = {"codexHome": str(home)}
    elif method == "initialized":
        continue
    elif method == "account/rateLimits/read":
        (home / "trace").write_text(",".join(pending))
        if home.name == "fresh" and pending.count(method) == 1:
            error = {"message": "failed to fetch codex rate limits: 502 Bad Gateway; body=internal"}
            print(json.dumps({"id": request["id"], "error": error}), flush=True)
            continue
        primary = {"windowDurationMins": 300, "usedPercent": 0, "resetsAt": None}
        if home.name in ("moved", "fresh", "unknown"):
            primary.update(usedPercent=100, resetsAt=now + 7200)
        if home.name == "denied":
            primary.update(usedPercent=20, resetsAt=now + 1800)
        limits = {"primary": primary, "secondary": None, "planType": "plus"}
        if home.name == "green":
            primary["resetsAt"] = now + 18000
        if home.name in (".codex", "green"):
            limits["secondary"] = {"windowDurationMins": 10080, "usedPercent": 20, "resetsAt": now + 86400}
        if home.name == "clear":
            limits["primary"] = {"windowDurationMins": 10080, "usedPercent": 20, "resetsAt": now + 86400}
        if home.name == "workspace":
            limits["rateLimitReachedType"] = "workspace_member_credits_depleted"
        result = {"accountId": home.name, "rateLimits": limits}
        if home.name == "denied":
            result["ordinaryUsageAllowed"] = False
        if home.name == "broken":
            print(json.dumps({"id": request["id"], "error": {"message": "auth failed"}}), flush=True)
            continue
    else:
        raise AssertionError(method)
    print(json.dumps({"id": request["id"], "result": result}), flush=True)
"""
    )
    binary.chmod(0o700)
    monkeypatch.setattr(quota, "resolve_real_codex", lambda _: str(binary))

    scheduled = []
    monkeypatch.setattr(
        quota, "schedule_wake", lambda binary, directory, homes: scheduled.extend(homes)
    )
    assert runner.main(["quota"]) == 1
    assert scheduled == [".codex", "green"]
    panel = capsys.readouterr().out
    expected_total = "剩余额度合计 · 5h 100%（1/2） · 周 80%（1/1 · 1 不适用）"
    assert panel.count(expected_total) == 1
    assert "上次合计" in panel and panel.count("上次额度查询") == 1
    assert "全部 Home · 已确认 8/9" in panel
    for name in [".codex", "fresh", "moved", "unknown", "denied"]:
        assert f"变更  {name}  [" in panel
    assert "clear  [可用 · 周刷新 " in panel and "变更  clear" not in panel
    assert "green  [可用 · 5h 刷新 " in panel and "变更  green" not in panel
    rows = {line.split()[1 if line.startswith("变更") else 0]: line
            for line in panel.splitlines() if "  [" in line}
    assert list(rows) == [".codex", "fresh", *sorted(set(names) - {"fresh"})]
    assert "套餐 Plus" in rows["clear"]
    assert "套餐 Pro Max" in rows["broken"] and "旧值" in rows["broken"]
    snapshots = quota.load_snapshots(tmp_path)
    for name in set(rows) - {"broken"}:
        assert snapshots[name]["identity"] == sha256(name.encode()).hexdigest()
    assert "周刷新 " in rows["green"]
    assert "5h 剩 100% · 周 剩 80%" in rows["green"]
    assert "5h 剩 0%" in rows["fresh"] and "周 剩" not in rows["fresh"]
    assert "周 剩 80%" in rows["clear"] and "5h 不适用" in rows["clear"]
    assert "剩" not in rows["broken"]
    assert "标记变更 6 · 未确认 1" in panel
    state = RotationState(tmp_path)
    assert ".codex" not in state.blocked
    assert state.blocked["broken"] == now + 3600
    assert state.blocked["workspace"] is None
    for name in [".codex", *names]:
        home = tmp_path / name if name == ".codex" else tmp_path / ".multicodex" / name
        expected = "initialize,initialized,account/rateLimits/read"
        if name == "fresh":
            expected += ",account/rateLimits/read"
        assert (home / "trace").read_text() == expected

    assert runner.main(["list"]) == 0
    listing = capsys.readouterr().out
    assert "变更" not in listing
    assert listing.count(expected_total) == 1
    assert listing.count("上次额度查询") == 1
    assert "全部 Home · 已确认 8/9" in listing
    assert "5h 剩 100% · 周 剩 80%" in listing
    assert "套餐 Plus" in listing and "套餐 Pro Max" in listing
    assert runner.main(["show"]) == 0
    assert "套餐 Plus" in capsys.readouterr().out
    assert "周刷新 " in next(line for line in listing.splitlines() if "green [" in line)


def test_refresh_does_not_override_a_new_foreground_mark_with_the_same_reset(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    home = tmp_path / ".codex"
    home.mkdir()
    now = int(time.time())
    state = RotationState(tmp_path)
    state.mark_blocked(".codex", now + 3600)
    version = state.quota_version(".codex")
    RotationState(tmp_path).mark_blocked(".codex", now + 3600)

    before, after, reason = publish_status(
        state,
        ".codex",
        version,
        Snapshot(Window(0, None), None, False, False, True),
        now,
        False,
        refresh_only=True,
    )
    assert before == after
    assert reason == "标记已被其他操作更新"
    assert state.blocked[".codex"] == now + 3600


def test_uncertain_result_does_not_clear_workspace_marker(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".codex").mkdir()
    state = RotationState(tmp_path)
    state.mark_blocked(".codex", None)
    before, after, reason = publish_status(
        state,
        ".codex",
        state.quota_version(".codex"),
        Snapshot(Window(0, None), None, False, False, False),
        int(time.time()),
        True,
        refresh_only=True,
    )
    assert before == after == "不可用 · 恢复时间未知"
    assert "未确认" in reason


@pytest.mark.parametrize("owner", ["owner", "member"])
@pytest.mark.parametrize("old_minutes", [None, 60])
def test_business_credits_stop_uses_the_reported_five_hour_reset(
    tmp_path, monkeypatch, owner, old_minutes
):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".codex").mkdir()
    state = RotationState(tmp_path)
    now = int(time.time())
    reset = now + 3600
    state.mark_blocked(".codex", now + old_minutes * 60 if old_minutes else None)
    snapshot = parse_snapshot(
        {
            "ordinaryUsageAllowed": False,
            "rateLimits": {
                "rateLimitReachedType": f"workspace_{owner}_credits_depleted",
                "primary": {"usedPercent": 100, "windowDurationMins": 300, "resetsAt": reset},
                "secondary": {
                    "usedPercent": 27,
                    "windowDurationMins": 10080,
                    "resetsAt": now + 86400,
                },
            },
        }
    )
    before, after, reason = publish_status(
        state,
        ".codex",
        state.quota_version(".codex"),
        snapshot,
        now,
        True,
        refresh_only=True,
    )
    assert reason is None
    assert state.blocked[".codex"] == reset
    assert "工作区受限" in after


def test_business_spend_cap_uses_its_own_reset_or_preserves_the_previous_time(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".codex").mkdir()
    state = RotationState(tmp_path)
    now = int(time.time())
    state.mark_blocked(".codex", now + 3600)
    bounds = {
        "spendControlReached": True,
        "primary": {"usedPercent": 100, "windowDurationMins": 300, "resetsAt": now + 1800},
        "secondary": None,
    }
    for cap in (None, {"remainingPercent": 0, "resetsAt": now + 7200}):
        snapshot = parse_snapshot({"rateLimits": {**bounds, "individualLimit": cap}})
        publish_status(
            state,
            ".codex",
            state.quota_version(".codex"),
            snapshot,
            now,
            True,
            refresh_only=True,
        )
        assert state.blocked[".codex"] == (cap["resetsAt"] if cap else now + 3600)


def test_timeout_keeps_original_marker_and_removed_home_stays_absent(tmp_path, monkeypatch):
    from contextlib import contextmanager

    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".codex").mkdir()
    state = RotationState(tmp_path)
    state.mark_blocked(".codex", None)

    @contextmanager
    def timed_out(*args, **kwargs):
        raise TimeoutError
        yield

    monkeypatch.setattr(quota, "probe_connection", timed_out)
    before, after, reason, wake = quota._refresh_home("/fixture", tmp_path, ".codex")
    assert before == after == "不可用 · 恢复时间未知"
    assert "查询超时" in reason and not wake
    assert RotationState(tmp_path).blocked == {".codex": None}

    assert quota._refresh_home("/fixture", tmp_path, "gone") == (
        "目录缺失",
        "目录缺失",
        "Home 已移除，沿用当前标记",
        False,
    )


def test_blocked_home_hides_older_percentages(tmp_path, monkeypatch):
    import json

    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".codex").mkdir()
    state = RotationState(tmp_path)
    state.mark_blocked(".codex", int(time.time()) + 3600)
    write_auto_config(tmp_path / "home-wake.json", {
        ".codex": {"quota_revision": state.quota_revision[".codex"],
                   "status": {"short": {"used": 80, "reset": int(time.time()) + 3600}}},
    })
    assert "5h 剩 20%" in show.home_indicator(state, ".codex", time.time(), color=False)
    state.mark_blocked(".codex", int(time.time()) + 3600)
    assert "5h 剩" not in show.home_indicator(state, ".codex", time.time(), color=False)
    state.forget_home(".codex")
    assert ".codex" not in json.loads((tmp_path / "home-wake.json").read_text())


def test_batch_fills_three_slots_deduplicates_and_refills(tmp_path, monkeypatch):
    import threading

    started = threading.Barrier(3, timeout=5)
    fourth = threading.Event()
    active = set()
    lock = threading.Lock()
    calls = []

    def refresh(binary, directory, name, stop):
        with lock:
            calls.append(name)
            active.add(name)
            assert len(active) <= 3
        try:
            if name in "abc":
                started.wait()
            if name in "ab":
                assert fourth.wait(5)
            if name == "d":
                fourth.set()
            return "可用", "可用", None, False
        finally:
            with lock:
                active.remove(name)

    monkeypatch.setattr(quota, "_refresh_home", refresh)
    stop = threading.Event()
    results = dict(quota.refresh_quota("fixture", tmp_path, list("aabcdef"), stop=stop))
    assert not stop.is_set()
    assert sorted(calls) == sorted(results) == list("abcdef")


def test_interrupt_reaps_private_servers_and_excludes_second_batch(tmp_path):
    binary = tmp_path / "fixture"
    binary.write_text(
        f"#!{sys.executable}\n"
        "import os, sys, pathlib\n"
        "sys.stdin.readline()\n"
        "home = pathlib.Path(os.environ['CODEX_HOME'])\n"
        "(home / 'pid').write_text(str(os.getpid()))\n"
        "sys.stdin.read()\n"
    )
    binary.chmod(0o700)
    homes = [tmp_path / ".codex", *(tmp_path / ".multicodex" / n for n in "abcd")]
    for home in homes:
        home.mkdir(parents=True)
    env = dict(os.environ, HOME=str(tmp_path), CODEX_AUTO_DIR=str(tmp_path / "state"),
               CODEX_AUTO_BIN=str(binary))
    cmd = [sys.executable, "-m", "codex_auto", "quota"]
    with subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        try:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not all((h / "pid").exists() for h in homes[:3]):
                time.sleep(0.02)
            pids = [int((h / "pid").read_text()) for h in homes[:3]]
            second = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=5)
            assert second.returncode == 2 and "已有额度查询" in second.stderr
            proc.send_signal(signal.SIGINT)
            proc.communicate(timeout=5)
            assert proc.returncode == 130
        finally:
            if proc.poll() is None:
                proc.kill()
    assert not any((h / "pid").exists() for h in homes[3:])
    assert not any(Path(f"/proc/{pid}").exists() for pid in pids)
    assert not list(tmp_path.glob(".ca-*"))
    with quota.quota_probe_lock(tmp_path / "state") as acquired:
        assert acquired


def test_totals_keep_valid_weekly_balances_on_blocked_homes(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CODEX_AUTO_HOME_GROUP", raising=False)
    (tmp_path / ".codex").mkdir()
    for name in ("north", "west", "expired", "outside", "workspace", "blocked"):
        (tmp_path / ".multicodex" / name).mkdir(parents=True)
    state = RotationState(tmp_path)
    state.set_group("work", ["north", "west", "expired", ".codex", "workspace", "blocked"])
    state.select("work")
    state.mark_blocked("blocked", 100)
    snapshots = {}
    for name, (short, weekly) in {
        "north": (40, 70), "west": (20, 10), "expired": (40, 70),
        ".codex": (100, 5), "outside": (20, 5), "workspace": (5, 5), "blocked": (5, 5),
    }.items():
        reset = 100 if name == "expired" else 101
        snapshots[name] = {
            "identity": "same-account" if name in ("north", "west") else name,
            "status": {"short": {"used": short, "reset": reset},
                       "week": {"used": weekly, "reset": reset}},
            "quota_revision": state.quota_revision.get(name),
        }
    snapshots["workspace"]["status"]["hard_stop"] = True
    write_auto_config(tmp_path / "home-wake.json", snapshots)
    view = quota.read_quota(state=state, now=100)
    assert (view.short.remaining, view.short.confirmed, view.short.total) == (140, 2, 6)
    assert (view.week.remaining, view.week.confirmed, view.week.total) == (405, 5, 6)
    assert view.available_count == 3  # Expired readings do not block a Home.
    rows = {row.name: row for row in view.rows}
    assert rows["north"].duplicate_account and rows["west"].duplicate_account
    assert rows[".codex"].short == 0 and not rows[".codex"].available
    assert rows["expired"].short is None and rows["expired"].stale
    assert not rows["workspace"].available
    assert rows["blocked"].status == "到期待查"
    assert not rows["outside"].in_scope and view.rows[-1].name == "outside"
    partial = quota.read_quota(state=state, confirmed={"west", "outside"}, now=100)
    assert partial.short.remaining == 80
    assert partial.week.remaining == 90
    with state.edit():
        state.blocked["north"] = 102
        state.blocked["west"] = 102
    empty = quota.read_quota(state=state, now=100)
    assert empty.short.remaining is None
    assert empty.week.remaining == 405
    state.delete_group("work")
    ungrouped = quota.read_quota(state=RotationState(tmp_path), now=100)
    assert ungrouped.group is None and ungrouped.issue is None
    assert ungrouped.short.total == 7 and ungrouped.short.remaining == 80
    missing = quota.read_quota(state=state, group="work", now=100)
    assert missing.issue and missing.short.total == 0 and missing.short.remaining is None


def test_weekly_zero_is_confirmed_but_excludes_short_balance(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CODEX_AUTO_HOME_GROUP", raising=False)
    (tmp_path / ".codex").mkdir()
    write_auto_config(tmp_path / "home-wake.json", {
        ".codex": {"status": {"short": {"used": 43}, "week": {"used": 100}}},
    })
    view = quota.read_quota(directory=tmp_path, now=100)
    assert (view.week.remaining, view.week.confirmed) == (0, 1)
    assert (view.short.remaining, view.short.confirmed) == (None, 0)
    assert view.available_count == 0


def test_totals_deduplicate_only_the_same_physical_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CODEX_AUTO_HOME_GROUP", raising=False)
    directory = tmp_path / ".multicodex" / "same"
    directory.mkdir(parents=True)
    (tmp_path / ".codex").symlink_to(directory, target_is_directory=True)
    write_auto_config(tmp_path / "home-wake.json", {
        name: {"identity": "same", "status": {"short": {"used": 30, "reset": None}}}
        for name in (".codex", "same")
    })
    view = quota.read_quota(directory=tmp_path, now=100)
    assert (view.short.remaining, view.short.confirmed, view.short.total) == (70, 1, 1)
    assert all(not row.duplicate_account for row in view.rows)


def test_expiry_recheck_is_query_only_and_coalesces_concurrent_launches(
    tmp_path, monkeypatch, capfd,
):
    from codex_auto import quota_recheck

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_AUTO_DIR", str(tmp_path))
    active = tmp_path / ".codex"
    active.mkdir()
    for name in ("expired", "future", "unknown"):
        (tmp_path / ".multicodex" / name).mkdir(parents=True)
    state = RotationState(tmp_path)
    now = int(time.time())
    state.mark_blocked("expired", now - 1)
    state.mark_blocked("future", now + 100)
    state.mark_blocked("unknown", None)
    pending = quota_recheck.pending_rechecks(state, [".codex", "expired", "future", "unknown"])
    assert list(pending) == ["expired"]
    binary = tmp_path / "native"
    binary.write_text(
        f"#!{sys.executable}\n"
        + r"""
import json, os, sys, time
from pathlib import Path
home = Path(os.environ["CODEX_HOME"])
assert home.name == "expired"
for line in sys.stdin:
    request = json.loads(line)
    method = request["method"]
    with (home / "trace").open("a") as trace:
        trace.write(method + "\n")
    if method == "initialize":
        result = {"codexHome": str(home)}
    elif method == "initialized":
        continue
    elif method == "account/rateLimits/read":
        time.sleep(0.3)
        result = {"rateLimits": {
            "primary": {"windowDurationMins": 300, "usedPercent": 0, "resetsAt": None},
            "secondary": None,
        }}
    else:
        raise AssertionError(method)
    print(json.dumps({"id": request["id"], "result": result}), flush=True)
"""
    )
    binary.chmod(0o700)
    workers = [
        quota_recheck.schedule_expired_recheck(str(binary), tmp_path, pending)
        for _ in range(2)
    ]
    assert workers[0] is not None
    for worker in workers:
        if worker is not None:
            assert worker.wait(timeout=10) == 0
    assert capfd.readouterr() == ("", "")
    assert (tmp_path / ".multicodex/expired/trace").read_text().splitlines() == [
        "initialize", "initialized", "account/rateLimits/read",
    ]
    state.load()
    assert state.available("expired", time.time())
    assert not state.available("future", time.time()) and not state.available("unknown", time.time())
    assert "wake_window" not in quota.load_snapshots(tmp_path)["expired"]


def test_expiry_recheck_failure_cools_down_by_marker_version(tmp_path, monkeypatch):
    from codex_auto import quota_recheck

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr("codex_auto.storage.AUTO_DIR", tmp_path)
    (tmp_path / ".codex").mkdir()
    state = RotationState(tmp_path)
    now = int(time.time())
    state.mark_blocked(".codex", now - 5)
    calls = []

    def refresh(binary, directory, name, stop, *, expected):
        calls.append(expected)
        return quota.QuotaRefresh("到期待查", "到期待查", "查询超时", False)

    monkeypatch.setattr(quota_recheck, "_refresh_home", refresh)

    def recheck():
        pending = quota_recheck.pending_rechecks(state, [".codex"])
        return quota_recheck.recheck_expired("fixture", state, pending, first_available=True)

    assert recheck() == set()
    assert recheck() == set()
    assert len(calls) == 1
    assert state.status(".codex", now) == "到期待查"
    state.mark_blocked(".codex", now - 5)
    assert recheck() == set()
    assert len(calls) == 2 and calls[1][0] == calls[0][0] + 1


def test_expiry_reply_does_not_replace_a_new_foreground_stop(tmp_path, monkeypatch):
    from contextlib import contextmanager

    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".codex").mkdir()
    state = RotationState(tmp_path)
    now = int(time.time())
    state.mark_blocked(".codex", now - 1)
    original = state.quota_version(".codex")

    class Client:
        def initialize(self, home):
            assert home == tmp_path / ".codex"

        def snapshot(self, *, timeout):
            assert timeout == 5
            state.mark_blocked(".codex", now + 7200, workspace=True)
            return "account", Snapshot(Window(0, None), None, False, False, True)

    @contextmanager
    def connection(*args, **kwargs):
        assert kwargs == {"reuse_daemon": False, "quiet": True}
        yield None

    monkeypatch.setattr(quota, "probe_connection", connection)
    monkeypatch.setattr(quota, "WakeClient", lambda *args, **kwargs: Client())

    result = quota._refresh_home("fixture", tmp_path, ".codex", expected=original)
    assert result.reason == "标记已被其他操作更新" and not result.wake
    assert state.blocked[".codex"] == now + 7200
    assert not (tmp_path / "home-wake.json").exists()


def test_indicator_shows_both_windows_without_repeating_block_time(tmp_path, monkeypatch):
    from datetime import datetime

    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".codex").mkdir()
    state = RotationState(tmp_path)
    now = int(time.time())
    week = now + 86400
    state.mark_blocked(".codex", week)
    write_auto_config(tmp_path / "home-wake.json", {".codex": {
        "quota_revision": state.quota_revision[".codex"],
        "status": {"short": {"used": 12, "reset": now + 3600},
                   "week": {"used": 100, "reset": week}},
    }})
    text = show.home_indicator(state, ".codex", now, color=False)
    stamp = datetime.fromtimestamp(week).astimezone().strftime("%m-%d %H:%M %Z")
    assert text.count(stamp) == 1 and f"周刷新 {stamp}" in text
    assert "5h 刷新" in text and "不可用" in text
    later = show.home_indicator(state, ".codex", now + 3601, color=False)
    assert "5h 刷新" not in later and "周刷新" in later
    state.mark_blocked(".codex", week + 1)
    assert "周刷新" not in show.home_indicator(state, ".codex", now, color=False)
