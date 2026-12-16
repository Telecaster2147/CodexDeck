import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from codex_auto import cli, runner
from codex_auto.quota_events import QuotaFailure, TurnEvents, recovery_time
from codex_auto.rotation import RotationState

THREAD = "019b0000-aaaa-7aaa-8aaa-aaaaaaaaaaaa"
OBSERVED = datetime(2026, 12, 9, 15, 0, 30, tzinfo=UTC)


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("Try again at 3:00 PM.", datetime(2026, 12, 9, 15, 0, tzinfo=UTC)),
        ("or try again at Dec 10th, 2026 1:05 AM.", datetime(2026, 12, 10, 1, 5, tzinfo=UTC)),
        ("Try again at 2026-12-10T01:05:00+08:00.", datetime(2026, 12, 9, 17, 5, tzinfo=UTC)),
        ("Try again in 2 minutes.", datetime(2026, 12, 9, 15, 2, 30, tzinfo=UTC)),
        ("Try again later.", None),
        ("Try again at 73:42 PM.", None),
    ],
)
def test_recovery_time_from_message(message, expected):
    assert recovery_time(message, OBSERVED) == (None if expected is None else expected.timestamp())


def test_only_final_usage_failure_of_open_thread_triggers_rotation():
    events = TurnEvents()
    events.client({"id": 1, "method": "thread/resume"})
    events.server({"id": 1, "result": {"thread": {"id": THREAD, "cwd": "/work"}}}, OBSERVED)
    error = {"codexErrorInfo": "usageLimitExceeded", "message": "Try again in 2 minutes."}

    def notify(thread, method, fields):
        return events.server({"method": method, "params": {"threadId": thread, **fields}}, OBSERVED)

    turn = {"id": "t1", "status": "failed", "error": error}
    assert notify("other-thread", "turn/completed", {"turn": turn}) is None
    assert notify(THREAD, "error", {"turnId": "t1", "error": error, "willRetry": True}) is None
    assert notify(THREAD, "item/completed", {"turn": turn}) is None
    unrelated = {**turn, "error": {"codexErrorInfo": "other", "message": error["message"]}}
    assert notify(THREAD, "turn/completed", {"turn": unrelated}) is None
    assert notify("other-thread", "error", {"turnId": "t1", "error": error, "willRetry": False}) is None
    assert notify(THREAD, "error", {"turnId": "t1", "error": error, "willRetry": False}) == QuotaFailure(
        THREAD, Path("/work"), 1796828550, interrupted_turn="t1"
    )
    assert notify(THREAD, "turn/completed", {"turn": turn}) is None


@pytest.mark.parametrize("notification", [True, False])
def test_quota_stop_can_have_a_completed_turn(tmp_path, notification):
    import sqlite3

    from codex_auto.quota_events import read_exit_quota

    db = sqlite3.connect(tmp_path / "logs_2.sqlite")
    db.execute("CREATE TABLE logs(id INTEGER PRIMARY KEY, ts, ts_nanos, target, thread_id, feedback_log_body)")
    stamp = int(OBSERVED.timestamp())
    message = "You’ve hit your usage limit. Try again in 2 minutes."

    def record(thread, turn_id):
        with db:
            db.execute(
                "INSERT INTO logs(ts,ts_nanos,target,thread_id,feedback_log_body) VALUES (?,0,?,?,?)",
                (stamp, "codex_core::session::turn", thread, f"turn.id={turn_id}}}: Turn error: {message}"),
            )

    def logged(thread, turn):
        return read_exit_quota(tmp_path, 0, thread_id=thread, turn_id=turn)

    events = TurnEvents(logged_failure=logged)
    events.client({"id": 1, "method": "thread/resume"})
    events.server({"id": 1, "result": {"thread": {"id": THREAD, "cwd": "/work"}}}, OBSERVED)

    def turn(method, tid):
        return events.server(
            {"method": method, "params": {"threadId": THREAD, "turn": {"id": tid, "status": "completed"}}},
            OBSERVED,
        )

    record("child", "other")
    record(THREAD, "unrelated")
    turn("turn/started", "other")
    assert turn("turn/completed", "other") is None
    turn("turn/started", "quota")
    if notification:
        failure = events.server({
            "method": "error", "params": {"threadId": THREAD, "turnId": "quota",
                                          "willRetry": False, "error": {"message": message}},
        }, OBSERVED)
    else:
        record(THREAD, "quota")
        record("child", "quota")
        failure = turn("turn/completed", "quota")
    assert failure == QuotaFailure(
        THREAD, Path("/work"), stamp + 120, interrupted_turn="quota",
    )
    assert turn("turn/completed", "quota") is None
    db.close()


@pytest.mark.parametrize("running", [False, True])
def test_workspace_hard_stop_without_a_foreground_error(running):
    events = TurnEvents()
    events.client({"id": 1, "method": "thread/resume"})
    events.server({"id": 1, "result": {"thread": {"id": THREAD, "cwd": "/work"}}}, OBSERVED)
    turn = {"threadId": THREAD, "turn": {"id": "foreground"}}
    if running:
        events.server({"method": "turn/started", "params": turn}, OBSERVED)

    def snapshot(**fields):
        return events.server(
            {"method": "account/rateLimits/updated", "params": {"rateLimits": fields}}, OBSERVED
        )

    assert snapshot(primary={"usedPercent": 92}) is None
    assert snapshot(rateLimitReachedType="rate_limit_reached") is None
    assert snapshot(limitId="some-model", spendControlReached=True) is None
    assert not events.workspace_blocked
    failure = snapshot(rateLimitReachedType="workspace_member_credits_depleted")
    expected = QuotaFailure(THREAD, Path("/work"), None, workspace=True)
    if running:
        assert failure is None
        other_thread = {"threadId": "child", "turn": {"id": "child-turn", "status": "failed"}}
        assert events.server({"method": "turn/completed", "params": other_thread}, OBSERVED) is None
        turn["turn"]["status"] = "completed"
        failure = events.server({"method": "turn/completed", "params": turn}, OBSERVED)
    assert failure == expected
    assert snapshot(rateLimitReachedType="workspace_member_credits_depleted") is None


@pytest.mark.parametrize("user_interrupt", [True, False])
def test_workspace_stop_during_turn_can_continue_unless_user_interrupted(user_interrupt):
    events = TurnEvents()
    events.client({"id": 1, "method": "thread/resume"})
    events.server({"id": 1, "result": {"thread": {"id": THREAD, "cwd": "/work"}}}, OBSERVED)
    event = {"threadId": THREAD, "turn": {"id": "t1"}}
    events.server({"method": "turn/started", "params": event}, OBSERVED)
    events.server(
        {
            "method": "account/rateLimits/updated",
            "params": {"rateLimits": {"rateLimitReachedType": "workspace_member_credits_depleted"}},
        },
        OBSERVED,
    )
    if user_interrupt:
        events.client(
            {"id": 2, "method": "turn/interrupt", "params": {"threadId": THREAD, "turnId": "t1"}}
        )
    event["turn"]["status"] = "interrupted"
    failure = events.server({"method": "turn/completed", "params": event}, OBSERVED)
    assert failure == QuotaFailure(
        THREAD,
        Path("/work"),
        None,
        workspace=True,
        interrupted_turn=None if user_interrupt else "t1",
    )


def test_startup_workspace_stop_waits_for_selected_thread():
    events = TurnEvents()
    events.client({"id": 1, "method": "account/rateLimits/read"})
    result = {"rateLimits": {"rateLimitReachedType": "workspace_member_credits_depleted"}}
    assert events.server({"id": 1, "result": result}, OBSERVED) is None
    events.client({"id": 2, "method": "thread/resume"})
    response = {"id": 2, "result": {"thread": {"id": THREAD, "cwd": "/work"}}}
    assert events.server(response, OBSERVED) == QuotaFailure(
        THREAD, Path("/work"), None, workspace=True
    )
    assert not events.withhold


def test_workspace_credit_rpc_error_is_scoped_to_active_turn_request():
    events = TurnEvents()
    events.client({"id": 1, "method": "thread/resume"})
    events.server({"id": 1, "result": {"thread": {"id": THREAD, "cwd": "/work"}}}, OBSERVED)
    events.client({"id": 2, "method": "turn/start", "params": {"threadId": "child"}})
    error = {"message": "Your workspace is out of credits."}
    assert events.server({"id": 2, "error": error}, OBSERVED) is None
    events.client({"id": 3, "method": "turn/start", "params": {"threadId": THREAD}})
    assert events.server({"id": 3, "error": error}, OBSERVED) == QuotaFailure(
        THREAD, Path("/work"), None, workspace=True
    )


@pytest.fixture
def rotation(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    for key in (
        "CODEX_HOME",
        "CODEX_AUTO_HOME_GROUP",
        "CODEX_AUTO_ACCOUNT_SWITCH",
        "CODEX_NO_AUTO_SWITCH",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(cli, "AUTO_DIR", tmp_path)
    monkeypatch.setattr("codex_auto.config_ui.AUTO_DIR", tmp_path)
    monkeypatch.setattr(runner, "RotationState", lambda: RotationState(tmp_path))
    monkeypatch.setattr(runner, "log_note", lambda *args: None)
    monkeypatch.setattr("codex_auto.storage.AUTO_DIR", tmp_path)
    monkeypatch.setattr(
        "codex_auto.quota._refresh_home",
        lambda binary, directory, name, stop: ("不可用", "不可用", None, False),
    )
    monkeypatch.setattr(runner, "_sync_resume_goal", lambda *args: True)
    for name in (".codex", ".multicodex/b", ".multicodex/c"):
        (tmp_path / name).mkdir(parents=True)
    state = RotationState(tmp_path)
    state.set_group("work", [".codex", "b", "c"])
    state.select("work")
    return state


def test_state_expires_and_deletion_prunes_members(rotation):
    rotation.mark_blocked("b", 500)
    rotation.mark_blocked("c", None)
    loaded = RotationState(rotation.path.parent)
    assert not loaded.available("b", 499.999)
    assert not loaded.available("b", 500)
    assert loaded.pending_version("b", 500) == loaded.quota_version("b")
    assert loaded.status("b", 500) == "到期待查"
    assert not loaded.available("c", 999999)
    loaded.forget_home("b")
    assert loaded.members("work") == [".codex", "c"]
    assert loaded.available("b", 0)


def shared_rollout():
    sessions = Path.home() / ".codex" / "sessions"
    sessions.mkdir()
    (sessions / f"rollout-sample-{THREAD}.jsonl").touch()
    for name in ("b", "c"):
        (Path.home() / ".multicodex" / name / "sessions").symlink_to(sessions)


def test_round_robin_stops_when_every_home_fails(rotation, monkeypatch, capsys):
    calls = []
    shared_rollout()

    def exhausted(
        binary, args, home, *, resume_goal=None, interrupted_turn=None, trust_source=None,
        on_thread_opened=None, resume_model=None,
    ):
        assert resume_goal == (None if not calls else THREAD)
        assert interrupted_turn == (None if not calls else "t1")
        calls.append((home.name, args))
        return runner.EXHAUSTED, QuotaFailure(THREAD, Path.home(), None, interrupted_turn="t1")

    monkeypatch.setattr(runner, "_run_session", exhausted)
    monkeypatch.setattr(runner, "_ensure_resume", lambda *args: True)
    assert runner.run_rotation("/codex", ["original prompt"], ".codex", "work") == runner.EXHAUSTED
    assert [name for name, _ in calls] == [".codex", "b", "c"]
    assert calls[0][1] == ["original prompt"]
    assert all(args == ["--cd", str(Path.home()), "resume", THREAD] for _, args in calls[1:])
    assert "没有可继续轮换" in capsys.readouterr().err
    assert set(rotation.__class__(rotation.path.parent).blocked) == {".codex", "b", "c"}


@pytest.mark.parametrize("already_blocked", [False, True])
def test_exhaustion_rechecks_quota_and_uses_recovered_home(rotation, monkeypatch, already_blocked):
    shared_rollout()
    calls = []
    queries = []
    limit = int(OBSERVED.timestamp()) + 10**9
    for name in ("b", "c") if not already_blocked else (".codex", "b", "c"):
        rotation.mark_blocked(name, limit)

    def session(binary, args, home, **kwargs):
        calls.append((home.name, args, kwargs))
        if not already_blocked and len(calls) == 1:
            return runner.EXHAUSTED, QuotaFailure(THREAD, Path.home(), limit, interrupted_turn="t1")
        return 0, None

    def refresh(binary, directory, name, stop):
        queries.append(name)
        if name == ".codex":
            RotationState(directory).clear_block(name)
            return "不可用", "可用", None, True
        return "不可用", "不可用", None, False

    monkeypatch.setattr(runner, "_run_session", session)
    monkeypatch.setattr(runner, "_ensure_resume", lambda *args: True)
    monkeypatch.setattr("codex_auto.quota._refresh_home", refresh)
    assert runner.run_rotation("/codex", ["hello"], ".codex", "work") == 0
    assert sorted(queries) == [".codex", "b", "c"]
    assert [name for name, _, _ in calls] == (
        [".codex"] if already_blocked else [".codex", ".codex"]
    )
    if not already_blocked:
        assert calls[-1][1][-2:] == ["resume", THREAD]
        assert calls[-1][2]["interrupted_turn"] == "t1"


def test_still_exhausted_after_refresh_exits_and_does_not_launch(rotation, monkeypatch, capsys):
    calls = []
    for name in rotation.members("work"):
        rotation.mark_blocked(name, None)

    def refresh(binary, directory, name, stop):
        calls.append(name)
        return "不可用", "不可用", "查询超时", False

    monkeypatch.setattr("codex_auto.quota._refresh_home", refresh)
    assert runner.run_rotation("/codex", [], ".codex", "work") == runner.EXHAUSTED
    assert sorted(calls) == [".codex", "b", "c"]
    assert "复核未确认 · 查询超时" in capsys.readouterr().err


def test_manual_toggle_bypasses_rotation_with_selected_group(rotation, monkeypatch):
    monkeypatch.setattr(runner, "should_wrap", lambda _: True)
    monkeypatch.setattr(runner, "resolve_real_codex", lambda _: "/codex")

    def native(exe, args, state, name, home):
        assert (exe, args, name, home) == ("/codex", ["hello"], ".codex", Path.home() / ".codex")
        return 0

    monkeypatch.setattr(runner, "_run_observed_native", native)
    assert runner.main(["--auto-no-account-switch", "hello"]) == 0


def test_interactive_launch_reports_missing_rotation_group(rotation, monkeypatch, capsys):
    rotation.select(None)
    monkeypatch.setattr(runner, "should_wrap", lambda _: True)
    monkeypatch.setattr(runner, "resolve_real_codex", lambda _: "/codex")

    def native(exe, args, state, name, home):
        assert exe == "/codex"
        return 0

    monkeypatch.setattr(runner, "_run_observed_native", native)
    assert runner.main(["resume", THREAD]) == 0
    assert "自动轮换未启用（未选择轮换组）" in capsys.readouterr().err


@pytest.mark.parametrize("workspace", [False, True])
def test_native_exit_records_fresh_local_quota(workspace, rotation, monkeypatch):
    import sqlite3
    import time
    from contextlib import closing
    from unittest.mock import Mock

    home = Path.home() / ".codex"
    now = int(time.time())
    fresh = (
        "Your workspace is out of credits. Ask your workspace owner to refill."
        if workspace
        else "You’ve hit your usage limit. Try again in 2 hours."
    )
    with closing(sqlite3.connect(home / "logs_2.sqlite")) as db:
        db.execute(
            "CREATE TABLE logs(id INTEGER PRIMARY KEY, ts, ts_nanos, target, feedback_log_body)"
        )
        db.executemany(
            "INSERT INTO logs(ts, ts_nanos, target, feedback_log_body) VALUES (?, ?, ?, ?)",
            [
                (now - 60, 0, "codex_core::session::turn", f"old: Turn error: {fresh}"),
                (now, 100, "codex_core::session::turn", f"current: Turn error: {fresh}"),
                (
                    now,
                    200,
                    "codex_tui::chatwidget",
                    "Turn diff: Turn error: Your workspace is out of credits.",
                ),
            ],
        )
        db.commit()
    read_status = Mock(return_value=now + 3600)
    monkeypatch.setattr(runner, "read_status_reset", read_status)
    runner._record_exit_quota("/codex", rotation, ".codex", home, now * 10**9 + 300)
    assert not rotation.blocked
    runner._record_exit_quota(
        "/codex", rotation, ".codex", home, now * 10**9,
        QuotaFailure(THREAD, home, None if workspace else now + 7200, workspace=workspace),
    )
    assert rotation.blocked[".codex"] == now + (3600 if workspace else 7200)
    assert read_status.call_count == int(workspace)


def test_startup_uses_local_marker_without_probing_unknown_reset(rotation, monkeypatch):
    from unittest.mock import Mock

    rotation.mark_blocked(".codex", None)
    fail = Mock(side_effect=AssertionError("launch must not query quotas"))
    monkeypatch.setattr(runner, "read_status_reset", fail)
    native = Mock(return_value=(0, None))
    monkeypatch.setattr(runner, "_run_session", native)
    assert runner.run_rotation("/codex", [], ".codex", "work") == 0
    assert native.call_args.args[2] == Path.home() / ".multicodex/b"
    assert (
        runner._run_observed_native("/codex", [], rotation, ".codex", Path.home() / ".codex") == 0
    )
    fail.assert_not_called()


@pytest.mark.parametrize("align_code", [0, 2])
def test_resume_runs_scoped_alignment_only_on_failure(tmp_path, monkeypatch, align_code):
    from unittest.mock import Mock

    destination = tmp_path / "backup"
    failure = QuotaFailure(THREAD, tmp_path, None)
    probe = Mock(side_effect=[False, True])
    run = Mock(return_value=runner.subprocess.CompletedProcess([], align_code))
    monkeypatch.setattr(runner, "can_resume", probe)
    monkeypatch.setattr(runner.subprocess, "run", run)

    assert runner._ensure_resume("/native/codex", destination, failure) is (align_code == 0)
    base = [
        runner.sys.executable, "-m", "codexdeck_management.sessions",
        "--codex-bin", "/native/codex", "--codex-home", str(destination),
    ]
    commands = [call.args[0] for call in run.call_args_list]
    assert commands == [base + ["align", "-e"]] + (
        [base + ["repair-spawn-index", THREAD, "-e"]] if align_code == 0 else []
    )
    assert probe.call_count == (2 if align_code == 0 else 1)


def test_resume_helpers_keep_stdout_and_stderr_off_the_tui(tmp_path, monkeypatch, capfd):
    import subprocess
    import sys
    from unittest.mock import Mock

    from codex_auto import storage

    def bundled(command, **kwargs):
        assert command[:3] == [sys.executable, "-m", "codexdeck_management.sessions"]
        action = command[7]
        return subprocess.CompletedProcess(
            command, 2 if action == "sync-goal" else 0,
            f"{action} progress\n{action} diagnostic\n",
        )

    monkeypatch.setattr(runner.subprocess, "run", bundled)
    monkeypatch.setattr(storage, "AUTO_DIR", tmp_path)
    monkeypatch.setattr(runner, "can_resume", Mock(side_effect=[False, True]))
    monkeypatch.setattr(runner, "sync_project_trust", lambda *_: None)
    monkeypatch.setattr(runner, "_saved_resume_model", lambda *_: ("unavailable", "high"))
    monkeypatch.setattr(runner, "supports_resume_model", lambda *_: False)

    assert runner._prepare_manual_resume("/native", tmp_path, THREAD, False) is None
    assert capfd.readouterr() == ("", "")
    log = (tmp_path / "codex-auto.log").read_text()
    for command in ("align", "repair-spawn-index", "sync-goal"):
        assert command + " progress" in log and command + " diagnostic" in log
    assert "sync-goal · 退出码 2" in log
    assert "不支持 unavailable / high" in log


@pytest.mark.parametrize("repair_code", [0, 2])
def test_resume_checks_children_even_when_native_can_open_thread(tmp_path, monkeypatch, repair_code):
    from unittest.mock import Mock

    run = Mock(return_value=runner.subprocess.CompletedProcess([], repair_code))
    monkeypatch.setattr(runner.subprocess, "run", run)
    monkeypatch.setattr(runner, "can_resume", lambda *args: True)

    assert runner._ensure_resume("/codex", tmp_path, QuotaFailure(THREAD, tmp_path, None)) is (
        repair_code == 0
    )
    run.assert_called_once()
    assert run.call_args.args[0][-3:] == ["repair-spawn-index", THREAD, "-e"]


@pytest.mark.parametrize("can_open_c", [True, False])
def test_rotation_skips_resume_failures_without_marking_homes_blocked(
    rotation, monkeypatch, capsys, can_open_c
):
    calls = []
    shared_rollout()

    def run(
        binary, args, home, *, resume_goal=None, interrupted_turn=None, trust_source=None,
        on_thread_opened=None, resume_model=None,
    ):
        assert resume_goal == (None if not calls else THREAD)
        calls.append(home.name)
        if home.name == ".codex":
            return runner.EXHAUSTED, QuotaFailure(THREAD, Path.home(), None)
        assert args[-2:] == ["resume", THREAD]
        assert runner.active_home(cli.load_settings()).name == ".codex"
        assert on_thread_opened is not None
        on_thread_opened()
        return 0, None

    monkeypatch.setattr(runner, "_run_session", run)
    monkeypatch.setattr(
        runner, "_ensure_resume", lambda _binary, home, _failure: home.name == "c" and can_open_c
    )
    result = runner.run_rotation("/codex", ["prompt"], ".codex", "work")
    assert result == (0 if can_open_c else runner.RESUME_FAILED)
    assert calls == ([".codex", "c"] if can_open_c else [".codex"])
    assert RotationState(rotation.path.parent).blocked == {".codex": None}
    output = capsys.readouterr().err
    assert "b 无法恢复共享会话" in output
    assert runner.active_home(cli.load_settings()).name == ("c" if can_open_c else ".codex")
    if can_open_c:
        assert "切换到 c " in output and f"resume {THREAD}" in output
        assert "codex-auto --auto-home c --cd " in output
        assert str(Path.home() / ".multicodex/c") not in output


@pytest.mark.parametrize("supported", [True, False])
def test_rotation_passes_previous_model_only_when_supported(rotation, monkeypatch, capsys, supported):
    shared_rollout()
    calls = []

    def run(_binary, args, home, **kwargs):
        calls.append((home.name, args, kwargs.get("resume_model")))
        if home.name == ".codex":
            return runner.EXHAUSTED, QuotaFailure(
                THREAD, Path.home(), None, model="older-model", effort="high"
            )
        return 0, None

    def supports(_binary, env, model, effort):
        assert env["CODEX_HOME"] == str(Path.home() / ".multicodex/b")
        assert (model, effort) == ("older-model", "high")
        return supported

    monkeypatch.setattr(runner, "_run_session", run)
    monkeypatch.setattr(runner, "_ensure_resume", lambda *args: True)
    monkeypatch.setattr(runner, "supports_resume_model", supports)
    assert runner.run_rotation("/codex", [], ".codex", "work") == 0
    assert calls == [
        (".codex", [], None),
        ("b", ["--cd", str(Path.home()), "resume", THREAD],
         ("older-model", "high") if supported else None),
    ]
    assert ("不支持 older-model / high" in capsys.readouterr().err) is not supported


def test_quota_failure_carries_latest_model_for_the_active_thread():
    events = TurnEvents()
    params = {"threadId": THREAD}
    events.client({"id": 1, "method": "thread/resume", "params": params})
    events.server({
        "id": 1, "result": {
            "thread": {"id": THREAD, "cwd": "/work"}, "model": "default", "reasoningEffort": "low",
        },
    }, OBSERVED)
    for thread, model in ((THREAD, "selected"), ("other-thread", "unrelated")):
        events.server({
            "method": "thread/settings/updated",
            "params": {"threadId": thread, "threadSettings": {"model": model, "effort": "xhigh"}},
        }, OBSERVED)
    events.client({"id": 2, "method": "turn/start", "params": params})
    failure = events.server(
        {"id": 2, "error": {"message": "Your workspace is out of credits."}}, OBSERVED
    )
    assert (failure.model, failure.effort) == ("selected", "xhigh")


@pytest.mark.parametrize(
    ("model", "effort", "expected"),
    [("wanted", "high", True), ("wanted", "low", False), ("missing", None, False)],
)
def test_resume_model_checks_the_target_catalog_pages(monkeypatch, model, effort, expected):
    from contextlib import contextmanager

    from codex_auto import local_server

    @contextmanager
    def probe(*_args, **_kwargs):
        def request(number, method, params):
            assert method == "model/list" and params["includeHidden"]
            if number == 2:
                return {"data": [{"model": "other"}], "nextCursor": "next"}
            assert params["cursor"] == "next"
            return {
                "data": [{
                    "model": "wanted", "supportedReasoningEfforts": [{"reasoningEffort": "high"}],
                }],
            }

        yield request

    monkeypatch.setattr(local_server, "probe_session", probe)
    assert local_server.supports_resume_model("/native", {}, model, effort) is expected


def test_resume_model_does_not_apply_to_new_or_unrelated_threads():
    from codex_auto.local_server import apply_resume_model

    selection = ("selected", "high")
    for method, thread in (("thread/start", THREAD), ("thread/resume", "other")):
        message = {"method": method, "params": {"threadId": thread}}
        assert not apply_resume_model(message, THREAD, selection)
        assert message["params"] == {"threadId": thread}

    message = {"method": "thread/resume", "params": {"threadId": THREAD, "config": {"key": 1}}}
    assert apply_resume_model(message, THREAD, selection)
    assert message["params"] == {
        "threadId": THREAD, "model": "selected", "config": {"key": 1, "model_reasoning_effort": "high"},
    }


def test_startup_handoff_updates_config_for_new_terminal(rotation, monkeypatch):
    rotation.mark_blocked(".codex", int(OBSERVED.timestamp()) + 10**9)
    seen = []

    def run(_binary, _args, home, *, on_thread_opened, **_kwargs):
        assert home.name == "b"
        assert runner.active_home(cli.load_settings()).name == ".codex"
        on_thread_opened()
        return 0, None

    def config(home):
        seen.append(home)
        return 0

    monkeypatch.setattr(runner, "_run_session", run)
    monkeypatch.setattr(runner, "run_config", config)
    monkeypatch.setattr(runner, "prune_auto_log", lambda: None)
    assert runner.run_rotation("/codex", [], ".codex", "work") == 0
    assert runner.main(["-ac"]) == 0
    assert seen == [Path.home() / ".multicodex/b"]


def test_show_distinguishes_enabled_switch_from_rotation_without_group(rotation, capsys):
    from codex_auto.show import show_config

    rotation.select(None)
    show_config(Path.home() / ".codex", rotation)
    output = capsys.readouterr().out
    assert "自动切号开关  开启" in output
    assert "轮换状态  未启用（未选择轮换组）" in output


@pytest.mark.parametrize("status", ["paused", "usageLimited", "complete", "blocked"])
def test_rotated_goal_waits_for_native_resume_and_lookup(status):
    from codex_auto.local_server import ResumeGoal

    bridge = ResumeGoal(THREAD)
    goal = {"threadId": THREAD, "status": status, "objective": "Continue fixture"}
    bridge.client({"id": 1, "method": "thread/goal/get", "params": {"threadId": THREAD}})
    early = {"id": 1, "result": {"goal": goal}}
    assert bridge.server(early) == (early, None)
    bridge.client({"id": 2, "method": "thread/resume", "params": {"threadId": THREAD}})
    bridge.server({"id": 2, "result": {"thread": {"id": THREAD}}})
    bridge.client({"id": 3, "method": "thread/goal/get", "params": {"threadId": THREAD}})
    lookup = {"id": 3, "result": {"goal": goal}}
    response, request = bridge.server(lookup)
    if status != "usageLimited":
        assert (response, request) == (lookup, None)
        return
    assert response is None
    assert request["method"] == "thread/goal/set"
    assert request["params"] == {"threadId": THREAD, "status": "active"}
    assert bridge.server({"id": request["id"], "error": {"message": "denied"}}) == (lookup, None)
    assert bridge.server(lookup) == (lookup, None)


@pytest.mark.parametrize(
    ("latest_id", "status", "user_started", "should_send"),
    [
        ("failed-id", "idle", False, True),
        ("different-id", "idle", False, False),
        ("failed-id", "active", False, False),
        ("failed-id", "idle", True, False),
    ],
)
def test_auto_continue_requires_native_resume_and_the_same_latest_turn(
    latest_id, status, user_started, should_send
):
    from codex_auto.local_server import ResumeGoal

    resume = ResumeGoal(THREAD, "failed-id")
    resume.client({"method": "thread/resume", "id": 1, "params": {"threadId": THREAD}})
    resume.server({"id": 1, "result": {"thread": {"id": THREAD, "status": {"type": status}}}})
    resume.client({"method": "thread/goal/get", "id": 2, "params": {"threadId": THREAD}})
    lookup = {"id": 2, "result": {"goal": None}}
    response, request = resume.server(lookup)
    assert response == lookup
    if status == "active":
        assert request is None
        return
    assert request["method"] == "thread/turns/list"
    if user_started:
        resume.client({"method": "turn/start", "id": 3, "params": {"threadId": THREAD}})
    history = {"id": request["id"], "result": {"data": [{"id": latest_id, "status": "failed"}]}}
    reply, follow_up = resume.server(history)
    assert reply is None
    if should_send:
        assert follow_up["method"] == "turn/start"
        assert follow_up["params"] == {
            "threadId": THREAD,
            "input": [{"type": "text", "text": "continue"}],
        }
        assert resume.server(history) == (None, None)
    else:
        assert follow_up is None


def test_goal_resume_hides_prompt_only_after_activation_succeeds():
    from codex_auto.local_server import ResumeGoal

    resume = ResumeGoal(THREAD, "failed-id")
    resume.client({"method": "thread/resume", "id": 1, "params": {"threadId": THREAD}})
    resume.server({"id": 1, "result": {"thread": {"id": THREAD, "status": {"type": "idle"}}}})
    resume.client({"method": "thread/goal/get", "id": 2, "params": {"threadId": THREAD}})
    goal = {"threadId": THREAD, "status": "usageLimited"}
    reply, request = resume.server({"id": 2, "result": {"goal": goal}})
    assert reply is None and request["method"] == "thread/goal/set"
    active = {**goal, "status": "active"}
    assert resume.server({"id": request["id"], "result": {"goal": active}}) == (
        {"id": 2, "result": {"goal": active}},
        None,
    )


@pytest.mark.parametrize("has_goal", [False, True])
@pytest.mark.parametrize("notification_first", [False, True])
@pytest.mark.parametrize("summary", ["", "额度中断：fixture"])
def test_auto_continuation_sends_only_evidenced_reminder(has_goal, notification_first, summary):
    from codex_auto.local_server import ResumeGoal

    resume = ResumeGoal(THREAD, "failed-id")
    resume.handoff_summary = summary
    resume.client({"method": "thread/resume", "id": 1, "params": {"threadId": THREAD}})
    resume.server({"id": 1, "result": {"thread": {"id": THREAD, "status": {"type": "idle"}}}})
    resume.client({"method": "thread/goal/get", "id": 2, "params": {"threadId": THREAD}})
    goal = {"threadId": THREAD, "status": "usageLimited"} if has_goal else None
    _, request = resume.server({"id": 2, "result": {"goal": goal}})
    if has_goal:
        accepted = {"id": request["id"], "result": {"goal": {**goal, "status": "active"}}}
    else:
        _, request = resume.server(
            {"id": request["id"], "result": {"data": [{"id": "failed-id", "status": "failed"}]}}
        )
        accepted = {"id": request["id"], "result": {"turn": {"id": "new"}}}
    started = {"method": "turn/started", "params": {"threadId": THREAD, "turn": {"id": "new"}}}
    first, second = (started, accepted) if notification_first else (accepted, started)
    _, reminder = resume.server(first)
    assert reminder is None
    _, reminder = resume.server(second)
    if not summary:
        assert reminder is None
        assert resume.reminder_turn == "new" and resume.continuation_accepted
        return
    assert reminder["method"] == "turn/steer"
    assert reminder["params"] == {
        "threadId": THREAD,
        "expectedTurnId": "new",
        "input": [{
            "type": "text",
            "text": summary,
        }],
    }
    assert resume.server(started) == (started, None)
    assert resume.server({"id": reminder["id"], "result": {"turnId": "new"}}) == (None, None)


def test_resume_rejection_tries_next_home_without_blocking_rejected_peer(rotation, monkeypatch):
    shared_rollout()
    calls = []

    def run(
        binary, args, home, *, resume_goal=None, interrupted_turn=None, trust_source=None,
        on_thread_opened=None, resume_model=None,
    ):
        calls.append(home.name)
        if home.name == ".codex":
            return runner.EXHAUSTED, QuotaFailure(THREAD, Path.home(), None)
        if home.name == "b":
            raise runner.ResumeRejected(THREAD)
        assert resume_goal == THREAD
        return 0, None

    monkeypatch.setattr(runner, "_run_session", run)
    monkeypatch.setattr(runner, "_ensure_resume", lambda *args: True)
    assert runner.run_rotation("/codex", [], ".codex", "work") == 0
    assert calls == [".codex", "b", "c"]
    assert RotationState(rotation.path.parent).blocked == {".codex": None}


def test_resume_identity_requires_same_file_not_only_same_thread_id(tmp_path):
    failure = QuotaFailure(THREAD, tmp_path, None)
    source, target = tmp_path / "source", tmp_path / "target"
    for home in (source, target):
        sessions = home / "sessions"
        sessions.mkdir(parents=True)
        (sessions / f"rollout-duplicate-{THREAD}.jsonl").touch()
    assert runner._resume_args(failure, source, target) is None


def test_native_resume_rejection_does_not_count_unrelated_errors():
    from codex_auto.local_server import ResumeGoal

    goal = ResumeGoal(THREAD)
    goal.client({"id": 7, "method": "thread/resume", "params": {"threadId": THREAD}})
    goal.server({"id": 8, "error": {"message": "unrelated"}})
    assert not goal.rejected
    goal.server({"id": 7, "error": {"message": "resume failed"}})
    assert goal.rejected
    goal.client({"id": 9, "method": "thread/resume", "params": {"threadId": THREAD}})
    goal.server({"id": 9, "result": {"thread": {"id": THREAD}}})
    assert goal.resumed and not goal.rejected


def test_workspace_credit_error_and_exact_status_window():
    from codex_auto.quota_events import status_reset

    events = TurnEvents()
    events.client({"id": 1, "method": "thread/resume"})
    events.server({"id": 1, "result": {"thread": {"id": THREAD, "cwd": "/work"}}}, OBSERVED)
    message = {
        "method": "turn/completed",
        "params": {
            "threadId": THREAD,
            "turn": {
                "id": "credits",
                "status": "failed",
                "error": {
                    "message": "Your workspace is out of credits. Ask your workspace owner to refill."
                },
            },
        },
    }
    assert events.server(message, OBSERVED) == QuotaFailure(
        THREAD, Path("/work"), None, workspace=True, interrupted_turn="credits"
    )
    status = {
        "rateLimitsByLimitId": {
            "codex": {
                "primary": {"windowDurationMins": 300, "resetsAt": 800},
                "secondary": {"windowDurationMins": 10080, "resetsAt": 999},
            },
        }
    }
    assert status_reset(status, 500, workspace=True) == 800
    assert status_reset(status, 801, workspace=True) is None


def test_standard_status_uses_only_a_definitively_exhausted_window():
    from codex_auto.quota_events import status_reset

    short = {"windowDurationMins": 300, "usedPercent": 90, "resetsAt": 800}
    week = {"windowDurationMins": 10080, "usedPercent": 100, "resetsAt": 999}
    status = {"rateLimits": {"primary": short, "secondary": week}}
    assert status_reset(status, 500, workspace=False) == 999
    short["usedPercent"] = 100
    assert status_reset(status, 500, workspace=False) == 999
    del week["resetsAt"]
    assert status_reset(status, 500, workspace=False) is None
    short["usedPercent"] = week["usedPercent"] = 10
    assert status_reset(status, 500, workspace=False) is None


@pytest.mark.parametrize(
    ("signal", "workspace"),
    [
        (
            {
                "method": "turn/completed",
                "params": {
                    "threadId": THREAD,
                    "turn": {
                        "id": "credit-turn",
                        "status": "failed",
                        "error": {"message": "Your workspace is out of credits."},
                    },
                },
            },
            True,
        ),
        (
            {
                "method": "account/rateLimits/updated",
                "params": {
                    "rateLimits": {"rateLimitReachedType": "workspace_owner_credits_depleted"}
                },
            },
            True,
        ),
        (
            {
                "method": "turn/completed",
                "params": {
                    "threadId": THREAD,
                    "turn": {
                        "id": "plus-turn",
                        "status": "failed",
                        "error": {"message": "You’ve hit your usage limit."},
                    },
                },
            },
            False,
        ),
        (
            {
                "method": "error",
                "params": {
                    "threadId": THREAD,
                    "turnId": "plus-turn",
                    "willRetry": False,
                    "error": {"message": "You’ve hit your usage limit."},
                },
            },
            False,
        ),
    ],
)
def test_missing_reset_reads_status_before_releasing_rotation(
    tmp_path, monkeypatch, signal, workspace
):
    import json
    import sys
    import time

    from websockets.sync.client import unix_connect

    from codex_auto.local_server import native_server

    monkeypatch.setenv("HOME", str(tmp_path))
    reset = int(time.time()) + 3600
    binary = tmp_path / "fixture-codex"
    binary.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "def send(value):\n"
        "    print(json.dumps(value), flush=True)\n"
        "start = json.loads(sys.stdin.readline())\n"
        "thread = start['params']['threadId']\n"
        "send({'id': start['id'], 'result': {'thread': {'id': thread, 'cwd': '/work'}}})\n"
        f"send({signal!r})\n"
        "request = json.loads(sys.stdin.readline())\n"
        "assert request['method'] == 'account/rateLimits/read'\n"
        f"send({{'id': request['id'], 'result': {{'rateLimits': {{"
        f"'primary': {{'windowDurationMins': 300, 'usedPercent': 10, 'resetsAt': {reset}}},"
        f"'secondary': {{'windowDurationMins': 10080, 'usedPercent': 100, 'resetsAt': {reset + 86400}}}"
        "}}})\n"
        "send({'method': 'fixture/done'})\n"
    )
    binary.chmod(0o700)
    with native_server(str(binary), {}) as (socket, bridge):
        with unix_connect(socket, uri="ws://localhost") as conn:
            conn.send(
                json.dumps({"id": 1, "method": "thread/resume", "params": {"threadId": THREAD}})
            )
            assert json.loads(conn.recv(timeout=4))["id"] == 1
            assert json.loads(conn.recv(timeout=4)) == {"method": "fixture/done"}
            assert bridge.failures.get(timeout=4) == QuotaFailure(
                THREAD,
                Path("/work"),
                reset if workspace else reset + 86400,
                workspace=workspace,
                interrupted_turn=signal["params"].get("turnId") or signal["params"].get("turn", {}).get("id"),
            )


def test_native_picker_can_disconnect_and_initialize_main_connection(tmp_path, monkeypatch):
    import json
    import sys

    from websockets.sync.client import unix_connect

    from codex_auto.local_server import native_server

    monkeypatch.setenv("HOME", str(tmp_path))
    binary = tmp_path / "fixture-codex"
    binary.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "request = json.loads(sys.stdin.readline())\n"
        "assert request['method'] == 'initialize'\n"
        "print(json.dumps({'id': request['id'], 'result': {'pid': os.getpid()}}), flush=True)\n"
        "sys.stdin.read()\n"
    )
    binary.chmod(0o700)
    pids = []
    with native_server(str(binary), {}) as (socket, _):
        for request_id in (1, 2):
            with unix_connect(socket, uri="ws://localhost") as conn:
                conn.send(json.dumps({"id": request_id, "method": "initialize"}))
                reply = json.loads(conn.recv(timeout=4))
                assert reply["id"] == request_id
                pids.append(reply["result"]["pid"])
    assert pids[0] != pids[1]


def test_existing_home_daemon_is_reused_across_launches(tmp_path, monkeypatch):
    import json
    import os
    import threading
    from hashlib import sha256
    from tempfile import TemporaryDirectory

    from websockets.sync.client import unix_connect
    from websockets.sync.server import unix_serve

    from codex_auto import local_server

    monkeypatch.setenv("HOME", str(tmp_path))
    control = tmp_path / "app-server-control"
    control.mkdir(mode=0o700)
    alias = control / "app-server-control.sock"
    digest = sha256(os.fsencode(alias)).hexdigest()
    requests = []

    def daemon(conn):
        for message in conn:
            request = json.loads(message)
            requests.append(request["method"])
            conn.send(json.dumps({"id": request["id"], "result": {"daemon": True}}))

    with TemporaryDirectory(prefix=".daemon-test-", dir=Path.cwd()) as directory:
        # Keep the real Unix socket within the Linux address limit on deep CI checkouts.
        root = Path("/proc/self/cwd") / Path(directory).name
        monkeypatch.setattr(local_server, "_daemon_socket_root", lambda: root)
        alias.symlink_to(root / "unverified")
        assert local_server._local_daemon_socket(tmp_path) is None
        alias.unlink()
        alias.symlink_to(root / digest)
        with unix_serve(daemon, root / digest) as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                for _ in range(2):
                    with local_server.native_server(
                        "/no-private-backend", {"CODEX_HOME": str(tmp_path)}
                    ) as (sock, _):
                        with unix_connect(sock, uri="ws://localhost") as conn:
                            conn.send('{"id":1,"method":"thread/resume"}')
                            assert json.loads(conn.recv(timeout=3)) == {
                                "id": 1,
                                "result": {"daemon": True},
                            }
            finally:
                server.shutdown()
                worker.join(timeout=3)
    assert requests == ["thread/resume", "thread/resume"]


def test_private_backend_releases_inherited_writer_on_disconnect(tmp_path, monkeypatch):
    import fcntl
    import json
    import sys
    import time

    from websockets.sync.client import unix_connect

    from codex_auto.local_server import native_server

    monkeypatch.setenv("HOME", str(tmp_path))
    lock_path = tmp_path / "writer.lock"
    backend = tmp_path / "backend"
    child_code = (
        "import fcntl, time; "
        f"lock = open({str(lock_path)!r}, 'w'); "
        "fcntl.flock(lock, fcntl.LOCK_EX); "
        "print('{\"ready\":true}', flush=True); "
        "time.sleep(30)"
    )
    backend.write_text(
        f"#!{sys.executable}\n"
        "import subprocess, sys\n"
        "sys.stdin.readline()\n"
        f"subprocess.Popen([sys.executable, '-c', {child_code!r}])\n"
        "sys.stdin.read()\n"
    )
    backend.chmod(0o700)
    with native_server(str(backend), {}) as (sock, _):
        with unix_connect(sock, uri="ws://localhost") as conn:
            conn.send('{"id":1,"method":"initialize"}')
            assert json.loads(conn.recv(timeout=3)) == {"ready": True}
    with lock_path.open() as lock:
        deadline = time.monotonic() + 2
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.01)


def test_private_app_server_stderr_goes_to_log_not_terminal(tmp_path, monkeypatch, capfd):
    import sys

    from websockets.sync.client import unix_connect

    from codex_auto import local_server, storage

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(storage, "AUTO_DIR", tmp_path)
    backend = tmp_path / "native"
    backend.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        "print('app-server diagnostic', file=sys.stderr, flush=True)\n"
        "for line in sys.stdin: print(line.strip(), flush=True)\n"
    )
    backend.chmod(0o700)
    with local_server.native_server(str(backend), {"CODEX_HOME": str(tmp_path)}) as (sock, _):
        with unix_connect(sock, uri="ws://localhost") as conn:
            conn.send('{"id":1,"method":"initialize"}')
            assert '"initialize"' in conn.recv(timeout=3)
    assert "app-server diagnostic" not in capfd.readouterr().err
    assert "app-server stderr: app-server diagnostic" in (tmp_path / "codex-auto.log").read_text()


def test_switch_callback_waits_for_successful_native_thread_open(tmp_path, monkeypatch):
    import json
    import sys

    from websockets.sync.client import unix_connect

    from codex_auto.local_server import native_server

    monkeypatch.setenv("HOME", str(tmp_path))
    binary = tmp_path / "native"
    binary.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    req = json.loads(line)\n"
        "    reply = {'error': {'message': 'rejected'}} if req['id'] == 1 else "
        "{'result': {'thread': {'id': 'opened'}}}\n"
        "    print(json.dumps({'id': req['id'], **reply}), flush=True)\n"
    )
    binary.chmod(0o700)
    opened = []
    with native_server(
        str(binary), {"CODEX_HOME": str(tmp_path)}, on_thread_opened=lambda: opened.append(True),
    ) as (sock, _):
        with unix_connect(sock, uri="ws://localhost") as conn:
            for request_id, method, callbacks in (
                (0, "thread/read", []),
                (1, "thread/resume", []),
                (2, "thread/resume", [True]),
                (3, "thread/start", [True]),
            ):
                conn.send(json.dumps({"id": request_id, "method": method}))
                assert json.loads(conn.recv(timeout=3))["id"] == request_id
                assert opened == callbacks


def test_goal_clear_is_recorded_only_after_native_confirmation(tmp_path, monkeypatch):
    import json
    import sys

    from websockets.sync.client import unix_connect

    from codex_auto.local_server import LocalServer, native_server, record_goal_clear

    synced = []

    def sync_cleared_goal(server, tid):
        assert record_goal_clear(tmp_path, tid)
        synced.append(tid)

    monkeypatch.setattr(LocalServer, "sync_cleared_goal", sync_cleared_goal)
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "sessions").mkdir()
    binary = tmp_path / "native"
    binary.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    request = json.loads(line)\n"
        "    print(json.dumps({'id': request['id'], "
        "'result': {'cleared': request['id'] == 2}}), flush=True)\n"
    )
    binary.chmod(0o700)
    marker = tmp_path / "sessions" / ".codex-auto-goal-clears" / THREAD
    with native_server(str(binary), {"CODEX_HOME": str(tmp_path)}, rotate=False) as (sock, _):
        with unix_connect(sock, uri="ws://localhost") as conn:
            for request_id in (1, 2):
                conn.send(json.dumps({
                    "id": request_id, "method": "thread/goal/clear", "params": {"threadId": THREAD},
                }))
                assert json.loads(conn.recv(timeout=3))["result"]["cleared"] == (request_id == 2)
                assert marker.exists() == (request_id == 2)
    assert synced == [THREAD]
    assert int(marker.read_text()) > 0


def test_manual_resume_prepares_trust_history_goal_and_model_before_native_reads_it(tmp_path, monkeypatch):
    import json
    import sys

    from websockets.sync.client import unix_connect

    from codex_auto.local_server import native_server

    monkeypatch.setenv("HOME", str(tmp_path))
    goal_path = tmp_path / "goal"
    goal_path.write_text("usageLimited")
    binary = tmp_path / "native"
    binary.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "from pathlib import Path\n"
        f"goal = Path({str(goal_path)!r})\n"
        "for line in sys.stdin:\n"
        "    request = json.loads(line)\n"
        "    print(json.dumps({'id': request['id'], "
        "'result': {'goal': {'status': goal.read_text()}, "
        "'model': request['params'].get('model')}}), flush=True)\n"
    )
    binary.chmod(0o700)
    calls = []

    def sync(executable, home, thread_id):
        calls.append((executable, home, thread_id))
        goal_path.write_text("complete")
        return True

    monkeypatch.setattr(runner, "sync_project_trust", lambda exe: calls.append(("trust", exe)))
    monkeypatch.setattr(
        runner, "_ensure_resume",
        lambda exe, home, failure: calls.append(("history", home, failure.thread_id)) or True,
    )
    monkeypatch.setattr(runner, "_sync_resume_goal", sync)
    monkeypatch.setattr(runner, "_saved_resume_model", lambda *_: ("prior", "high"))
    monkeypatch.setattr(runner, "supports_resume_model", lambda *_: True)
    with native_server(
        str(binary),
        {"CODEX_HOME": str(tmp_path)},
        rotate=False,
        before_resume=lambda tid: runner._prepare_manual_resume(str(binary), tmp_path, tid, False),
    ) as (sock, _):
        with unix_connect(sock, uri="ws://localhost") as conn:
            for request_id, method, status in (
                (1, "thread/read", "usageLimited"),
                (2, "thread/resume", "complete"),
                (3, "thread/goal/get", "complete"),
            ):
                conn.send(
                    json.dumps({"id": request_id, "method": method, "params": {"threadId": THREAD}})
                )
                result = json.loads(conn.recv(timeout=3))["result"]
                assert result["goal"]["status"] == status
                assert result["model"] == ("prior" if method == "thread/resume" else None)
    assert calls == [
        ("trust", str(binary)), ("history", tmp_path, THREAD), (str(binary), tmp_path, THREAD),
    ]


def test_manual_resume_preserves_the_native_fallback_on_sync_failure(tmp_path, monkeypatch):
    from unittest.mock import Mock

    sync = Mock(side_effect=OSError)
    log = Mock()
    monkeypatch.setattr(runner, "sync_project_trust", lambda *_: None)
    monkeypatch.setattr(runner, "_ensure_resume", lambda *_: False)
    monkeypatch.setattr(runner, "_sync_resume_goal", sync)
    monkeypatch.setattr(runner, "log_note", log)
    assert not runner._prepare_resume("/native", tmp_path, QuotaFailure(THREAD, tmp_path, None), strict=True)
    sync.assert_not_called()
    assert runner._prepare_manual_resume("/native", tmp_path, THREAD, True) is None
    sync.assert_called_once_with("/native", tmp_path, THREAD)
    assert THREAD in log.call_args.args[1]


def test_manual_resume_uses_latest_persisted_model_across_read_chunks(tmp_path):
    import json

    sessions = tmp_path / "sessions"
    sessions.mkdir()
    path = sessions / f"rollout-test-{THREAD}.jsonl"
    def row(model, effort):
        return json.dumps({
            "type": "turn_context", "payload": {"model": model, "effort": effort},
        })

    path.write_text(row("old", "low") + "\n" + row("latest", "high") + "\n" + " " * 66000)
    assert runner._saved_resume_model(tmp_path, THREAD) == ("latest", "high")


def test_interactive_daemon_start_reuses_a_verified_socket(tmp_path, monkeypatch):
    from unittest.mock import Mock

    from codex_auto import local_server

    endpoint = tmp_path / "native.sock"
    socket = Mock(return_value=endpoint)
    launch = Mock(return_value=runner.subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(local_server, "_local_daemon_socket", socket)
    monkeypatch.setattr(local_server.subprocess, "run", launch)

    env = {"CODEX_HOME": str(tmp_path)}
    local_server.ensure_local_daemon("/native", env)
    launch.assert_not_called()
    assert local_server.LocalServer("/native", env).daemon_socket == endpoint

    socket.return_value = None
    local_server.ensure_local_daemon("/native", env)
    launch.assert_not_called()
    assert local_server.LocalServer("/native", env).daemon_socket is None
    env["CODEX_AUTO_PERSIST_DAEMON"] = "1"
    local_server.ensure_local_daemon("/native", env)
    assert launch.call_args.args[0] == ["/native", "app-server", "daemon", "start"]
    assert launch.call_args.kwargs["env"] == env


def test_goal_set_reselects_open_thread_and_ignores_other_windows():
    events = TurnEvents()
    for number, tid in enumerate((THREAD, "another")):
        events.client({"id": number, "method": "thread/resume", "params": {"threadId": tid}})
        events.server({"id": number, "result": {"thread": {"id": tid, "cwd": "/work"}}}, OBSERVED)
    events.client({"id": 3, "method": "thread/goal/set", "params": {"threadId": THREAD}})
    for tid in ("another", THREAD):
        event = {
            "method": "thread/goal/updated",
            "params": {"threadId": tid, "goal": {"threadId": tid, "status": "usageLimited"}},
        }
        failure = events.server(event, OBSERVED)
        if tid == THREAD:
            assert failure == QuotaFailure(THREAD, Path("/work"), None)
        else:
            assert failure is None


def test_goal_rotation_survives_missing_notifications(tmp_path, monkeypatch):
    import json
    import sqlite3
    import sys
    import time

    from websockets.sync.client import unix_connect

    from codex_auto import local_server, storage

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(storage, "AUTO_DIR", tmp_path)
    binary = tmp_path / "native"
    binary.write_text(
        f"#!{sys.executable}\n"
        "import sys, json\n"
        "for line in sys.stdin:\n"
        "    msg = json.loads(line)\n"
        "    thread = {'id': msg['params']['threadId'], 'cwd': '/work'}\n"
        "    print(json.dumps({'id': msg['id'], 'result': {'thread': thread}}), flush=True)\n"
    )
    binary.chmod(0o700)
    with sqlite3.connect(tmp_path / "goals_1.sqlite") as db:
        db.execute("CREATE TABLE thread_goals(thread_id TEXT PRIMARY KEY,status TEXT,updated_at_ms INTEGER)")
        db.execute("INSERT INTO thread_goals VALUES (?, 'usage_limited', 1)", (THREAD,))
        db.commit()
        assert not local_server._limited_goal(tmp_path, THREAD, time.time_ns())
        with local_server.native_server(str(binary), {"CODEX_HOME": str(tmp_path)}) as (sock, bridge):
            with unix_connect(sock, uri="ws://localhost") as conn:
                for i, method in enumerate(("thread/resume", "thread/goal/set")):
                    conn.send(json.dumps({"id": i, "method": method, "params": {"threadId": THREAD}}))
                    assert json.loads(conn.recv(timeout=4))["id"] == i
                db.execute("UPDATE thread_goals SET updated_at_ms=?", (time.time_ns() // 1_000_000,))
                db.commit()
                assert bridge.failures.get(timeout=5) == QuotaFailure(THREAD, Path("/work"), None)
                assert bridge.failures.empty()


@pytest.mark.parametrize("fields", [
    {"parentThreadId": THREAD}, {"threadSource": "subagent"}, {"source": {"subAgent": {}}},
    {"threadSource": "guardian_review"}, {"threadSource": "tui_side_chat"}, {"ephemeral": True},
])
def test_background_thread_never_owns_main_quota(fields):
    events = TurnEvents()
    events.client({"id": 1, "method": "thread/resume", "params": {"threadId": THREAD}})
    events.server({"id": 1, "result": {"thread": {"id": THREAD, "cwd": "/work"}}}, OBSERVED)
    events.client({"id": 2, "method": "thread/goal/set", "params": {"threadId": THREAD}})
    events.server({"method": "turn/started", "params": {"threadId": THREAD, "turn": {"id": "main"}}}, OBSERVED)
    events.client({"id": 3, "method": "thread/resume", "params": {"threadId": "child"}})
    child = {"id": "child", "cwd": "/work", **fields}
    events.server({"id": 3, "result": {"thread": child}}, OBSERVED)
    events.client({"id": 4, "method": "turn/start", "params": {"threadId": "child"}})
    assert events.active == (THREAD, Path("/work"))
    assert events.goal_thread == THREAD and events.running_turn == "main"
    error = {"codexErrorInfo": "usageLimitExceeded"}
    for tid, turn in (("child", "child-turn"), (THREAD, "stale"), (THREAD, "main")):
        failure = events.server({"method": "error", "params": {
            "threadId": tid, "turnId": turn, "error": error, "willRetry": False,
        }}, OBSERVED)
        assert bool(failure) == (turn == "main")


def test_late_open_and_turn_replies_do_not_replace_foreground():
    events = TurnEvents()
    for i, thread in enumerate(("first", "second")):
        events.client({"id": i, "method": "thread/resume", "params": {"threadId": thread}})
    for i, thread in ((1, "second"), (0, "first")):
        events.server({"id": i, "result": {"thread": {"id": thread, "cwd": "/work"}}}, OBSERVED)
    assert events.active[0] == "second"
    events.client({"id": 2, "method": "turn/start", "params": {"threadId": "first"}})
    events.client({"id": 3, "method": "turn/start", "params": {"threadId": "second"}})
    error = {"codexErrorInfo": "usageLimitExceeded"}
    assert events.server({"id": 2, "error": error}, OBSERVED) is None
    assert events.server({"id": 3, "error": error}, OBSERVED).thread_id == "second"


def test_ordinary_turn_log_recovery_without_notification(tmp_path, monkeypatch):
    import json
    import sqlite3
    import sys
    import time

    from websockets.sync.client import unix_connect

    from codex_auto import local_server, storage

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(storage, "AUTO_DIR", tmp_path)
    binary = tmp_path / "native"
    binary.write_text(
        f"#!{sys.executable}\n"
        "import sys, json\n"
        "for line in sys.stdin:\n"
        "    msg = json.loads(line)\n"
        "    thread = {'id': msg['params']['threadId'], 'cwd': '/work', "
        "'turns': [{'id': 'running', 'status': 'inProgress'}]}\n"
        "    print(json.dumps({'id': msg['id'], 'result': {'thread': thread}}), flush=True)\n"
    )
    binary.chmod(0o700)
    with sqlite3.connect(tmp_path / "logs_2.sqlite") as db:
        db.execute("CREATE TABLE logs(id INTEGER PRIMARY KEY, ts, ts_nanos, target, thread_id, feedback_log_body)")
        with local_server.native_server(str(binary), {"CODEX_HOME": str(tmp_path)}) as (sock, bridge):
            with unix_connect(sock, uri="ws://localhost") as conn:
                conn.send(json.dumps({"id": 1, "method": "thread/resume", "params": {"threadId": THREAD}}))
                assert json.loads(conn.recv(timeout=3))["id"] == 1
                stamp, nanos = divmod(time.time_ns(), 10**9)
                for tid, turn in ((THREAD, "running"), (THREAD, "old"), ("child", "running")):
                    db.execute(
                        "INSERT INTO logs VALUES(NULL,?,?,?,?,?)",
                        (stamp, nanos, "codex_core::session::turn", tid,
                         f"turn.id={turn}}}: Turn error: You’ve hit your usage limit. Try again in 2 minutes."),
                    )
                db.commit()
                assert bridge.failures.get(timeout=5) == QuotaFailure(
                    THREAD, Path("/work"), stamp + 120, interrupted_turn="running",
                )
                assert bridge.failures.empty()


def test_turn_start_reply_identifies_turn_without_start_notification():
    events = TurnEvents()
    events.client({"id": 1, "method": "thread/resume", "params": {"threadId": THREAD}})
    events.server({"id": 1, "result": {"thread": {"id": THREAD, "cwd": "/work"}}}, OBSERVED)
    events.client({"id": 2, "method": "turn/start", "params": {"threadId": THREAD}})
    events.server({"id": 2, "result": {"turn": {"id": "current", "status": "inProgress"}}}, OBSERVED)
    assert events.running_turn == "current"


def test_startup_keeps_an_available_home_and_rechecks_only_expired_peers(
    rotation, monkeypatch,
):
    from unittest.mock import Mock

    now = int(time.time())
    rotation.mark_blocked(".codex", now - 5)
    rotation.mark_blocked("c", now + 500)
    monkeypatch.setattr(runner, "sync_project_trust", lambda *_: None)
    schedule = Mock()
    session = Mock(return_value=(0, None))
    monkeypatch.setattr(runner, "schedule_expired_recheck", schedule)
    monkeypatch.setattr(runner, "_run_session", session)
    assert runner.run_rotation("/codex", [], ".codex", "work") == 0
    assert session.call_args.args[2] == Path.home() / ".multicodex" / "b"
    schedule.assert_called_once_with(
        "/codex", rotation.path.parent, {".codex": rotation.quota_version(".codex")},
    )
    rotation.clear_block(".codex")
    schedule.reset_mock()
    assert runner.run_rotation("/codex", [], ".codex", "work") == 0
    assert session.call_args.args[2] == Path.home() / ".codex"
    schedule.assert_not_called()


def test_startup_with_all_pending_stops_after_one_confirmed_candidate(rotation, monkeypatch):
    from unittest.mock import Mock

    from codex_auto import quota_recheck

    now = int(time.time())
    for name in rotation.members("work"):
        rotation.mark_blocked(name, now - 5)
    queried = []

    def probe(binary, directory, name, stop, *, expected):
        state = RotationState(directory)
        assert state.quota_version(name) == expected
        queried.append(name)
        if name == "b":
            state.clear_block(name)
            return "到期待查", "可用", None, False
        return "到期待查", "到期待查", "查询超时", False

    monkeypatch.setattr(quota_recheck, "_refresh_home", probe)
    monkeypatch.setattr(runner, "sync_project_trust", lambda *_: None)
    session = Mock(return_value=(0, None))
    monkeypatch.setattr(runner, "_run_session", session)
    assert runner.run_rotation("/codex", [], ".codex", "work") == 0
    assert queried == [".codex", "b"]
    assert session.call_args.args[2] == Path.home() / ".multicodex" / "b"


@pytest.mark.parametrize("explicit", ["argument", "env"])
def test_pending_home_is_respected_when_explicitly_requested(rotation, monkeypatch, explicit):
    from unittest.mock import Mock

    rotation.mark_blocked(".codex", int(time.time()) - 5)
    monkeypatch.setattr(runner, "should_wrap", lambda _: True)
    monkeypatch.setattr(runner, "resolve_real_codex", lambda _: "/codex")
    switch = Mock(side_effect=AssertionError("explicit selection must bypass rotation"))
    monkeypatch.setattr(runner, "run_rotation", switch)
    native = Mock(return_value=0)
    monkeypatch.setattr(runner, "_run_observed_native", native)
    args = ["hello"]
    if explicit == "argument":
        args = ["--auto-home", ".codex", *args]
    else:
        monkeypatch.setenv("CODEX_HOME", str(Path.home() / ".codex"))
    assert runner.main(args) == 0
    assert native.call_args.args[3:] == (".codex", Path.home() / ".codex")
    switch.assert_not_called()
