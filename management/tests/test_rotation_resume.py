"""Resume model, trust, handoff and continuation."""

from __future__ import annotations

from pathlib import Path

import pytest
from test_rotation import OBSERVED, THREAD, shared_rollout
from test_rotation import rotation as rotation

from codex_auto import cli, runner
from codex_auto.quota_events import QuotaFailure, TurnEvents
from codex_auto.rotation import RotationState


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
        on_thread_opened=None, resume_model=None, before_handoff=None,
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
        on_thread_opened=None, resume_model=None, before_handoff=None,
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
