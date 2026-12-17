from unittest.mock import Mock

import pytest

from codex_auto import runner
from codex_auto.cli import normalize_resume_args, resume_picker_args


@pytest.mark.parametrize("args", [["resume"], ["resume", "--last"], ["-m", "model", "resume"]])
def test_resume_searches_all_workspaces(args):
    assert resume_picker_args(args)
    assert "--all" in normalize_resume_args(args)


def test_home_selection_preserves_explicit_override_and_rejects_aliases(monkeypatch, tmp_path):
    from codex_auto.homes import active_home, create_home, home_path, list_homes

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    assert active_home({}) == tmp_path / ".codex"
    work = create_home("work")
    (work.parent / "alias").symlink_to(work)
    assert list_homes() == [".codex", "work"]
    with pytest.raises(ValueError):
        home_path("alias")
    with pytest.raises(ValueError):
        create_home("../escape")
    with pytest.raises(FileExistsError):
        create_home("work")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "custom"))
    assert active_home({"CODEX_AUTO_HOME": "work"}) == tmp_path / "custom"


def test_show_reports_auto_settings_without_reading_native_config(monkeypatch, tmp_path, capsys):
    from codex_auto import cli

    saved = tmp_path / ".multicodex" / "saved"
    saved.mkdir(parents=True)
    home = tmp_path / "override"
    home.mkdir()
    (tmp_path / "settings.json").write_text(
        '{"CODEX_AUTO_HOME":"saved","CODEX_AUTO_ACCOUNT_BACKEND":"retired"}'
    )
    (home / "config.toml").write_text("invalid native config = [\n")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setenv("CODEX_NO_AUTO_SWITCH", "1")
    monkeypatch.delenv("CODEX_AUTO_ACCOUNT_BACKEND", raising=False)
    monkeypatch.setattr(cli, "AUTO_DIR", tmp_path)
    native = Mock(side_effect=AssertionError("show must not launch Codex"))
    monkeypatch.setattr(runner.os, "execve", native)

    assert runner.main(["show"]) == 0
    native.assert_not_called()
    output = capsys.readouterr().out
    for value in ("当前 Home  override [未管理]", "未启用（环境变量关闭）", "轮换组"):
        assert value in output
    assert str(home) not in output
    assert str(saved) not in output
    assert runner.main(["home-path"]) == 0
    assert capsys.readouterr().out.strip() == str(home)
    assert "账号后端" not in output
    assert "config.toml" not in output
    assert "invalid native config" not in output


def test_show_distinguishes_primary_home_missing_from_unmanaged(monkeypatch, tmp_path, capsys):
    from codex_auto import cli, show
    from codex_auto.rotation import RotationState

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setattr(cli, "AUTO_DIR", tmp_path)
    monkeypatch.setattr(show, "AUTO_DIR", tmp_path)
    monkeypatch.setattr(show, "RotationState", lambda: RotationState(tmp_path))
    monkeypatch.setattr(runner, "resolve_real_codex", lambda *_a: "/usr/bin/codex")
    monkeypatch.setattr(show, "resolve_real_codex", lambda *_a: "/usr/bin/codex")

    assert runner.main(["show"]) == 0
    missing_out = capsys.readouterr().out
    assert "当前 Home  .codex [主 Home · 目录缺失]" in missing_out
    assert "自动配置同步  关闭" in missing_out
    assert "同步配置组  ui, presets, keymap" in missing_out
    assert ".codex [未管理]" not in missing_out
    assert "  .codex [目录缺失] · 当前" in missing_out

    (tmp_path / ".codex").mkdir()
    assert runner.main(["show"]) == 0
    ready_out = capsys.readouterr().out
    assert "当前 Home  .codex [可用]" in ready_out
    assert "  .codex [可用] · 当前" in ready_out


def test_list_shows_all_managed_homes_and_only_local_quota(monkeypatch, tmp_path, capsys):
    import time

    from codex_auto import cli, show
    from codex_auto.rotation import RotationState

    home = tmp_path / ".multicodex" / "work"
    home.mkdir(parents=True)
    (tmp_path / ".multicodex" / "other").mkdir()
    (tmp_path / ".codex").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setattr(cli, "AUTO_DIR", tmp_path)
    state = RotationState(tmp_path)
    monkeypatch.setattr(show, "RotationState", lambda: RotationState(tmp_path))
    state.mark_blocked("work", int(time.time()) + 3600)
    state.mark_blocked("other", None)
    before = state.path.read_bytes()
    native = Mock(side_effect=AssertionError("list must not launch Codex"))
    monkeypatch.setattr(runner.os, "execve", native)
    monkeypatch.setattr(runner, "resolve_real_codex", native)

    assert runner.main(["list"]) == 0
    native.assert_not_called()
    assert state.path.read_bytes() == before
    query, default, other, work, total = capsys.readouterr().out.splitlines()
    assert total.strip() == "剩余额度合计 · 5h 未知（0/3） · 周 未知（0/3）"
    assert query.strip() == "上次额度查询 · 暂无记录"
    assert default.strip() == ".codex [可用]"
    assert other.strip() == "other [不可用 · 恢复时间未知]"
    assert work.startswith("  work [不可用 · 刷新 ") and work.endswith("] · 当前")


@pytest.mark.parametrize("opened", [False, True])
def test_rotated_frontend_must_open_original_thread(tmp_path, monkeypatch, opened):
    from contextlib import contextmanager
    from queue import SimpleQueue
    from types import SimpleNamespace

    thread = "019b0000-aaaa-7aaa-8aaa-aaaaaaaaaaaa"

    @contextmanager
    def server(*_args, **_kwargs):
        yield tmp_path / "socket", SimpleNamespace(
            failures=SimpleQueue(), goal=SimpleNamespace(resumed=opened, rejected=False),
        )

    frontend = Mock(returncode=0)
    frontend.poll.return_value = 0
    monkeypatch.setattr(runner, "native_server", server)
    monkeypatch.setattr(runner, "ensure_local_daemon", Mock())
    monkeypatch.setattr(runner, "restore_terminal", Mock())
    monkeypatch.setattr(runner, "log_note", Mock())
    monkeypatch.setattr(runner.subprocess, "Popen", Mock(return_value=frontend))

    if opened:
        assert runner._run_session("/native", ["resume", thread], tmp_path, resume_goal=thread) == (0, None)
    else:
        with pytest.raises(runner.ResumeRejected, match=thread):
            runner._run_session("/native", ["resume", thread], tmp_path, resume_goal=thread)


@pytest.mark.parametrize("exit_code, interrupted, should_rotate", [(1, False, True), (0, False, False), (1, True, False)])
def test_exit_quota_fallback_is_scoped_and_respects_user_exit(tmp_path, monkeypatch, exit_code, interrupted, should_rotate):
    from contextlib import contextmanager
    from queue import SimpleQueue
    from types import SimpleNamespace

    from codex_auto.quota_events import LoggedQuota

    thread, turn = "main", "turn"
    events = SimpleNamespace(active=(thread, tmp_path), last_turn=turn,
                             user_interrupt=turn if interrupted else None, model=None, effort=None)
    bridge = SimpleNamespace(failures=SimpleQueue(), last_events=events, last_started_ns=123,
                             goal=SimpleNamespace(resumed=True))

    @contextmanager
    def server(*_args, **_kwargs):
        yield tmp_path / "socket", bridge

    frontend = Mock(returncode=exit_code)
    frontend.poll.return_value = exit_code
    read = Mock(return_value=LoggedQuota(456, False))
    monkeypatch.setattr(runner, "native_server", server)
    monkeypatch.setattr(runner, "ensure_local_daemon", Mock())
    monkeypatch.setattr(runner, "deduplicate_installs", Mock())
    monkeypatch.setattr(runner, "restore_terminal", Mock())
    monkeypatch.setattr(runner, "log_note", Mock())
    monkeypatch.setattr(runner.subprocess, "Popen", Mock(return_value=frontend))
    monkeypatch.setattr(runner, "read_exit_quota", read)
    code, failure = runner._run_session("/native", [], tmp_path)
    assert (failure is not None) is should_rotate
    if should_rotate:
        assert code == runner.EXHAUSTED and failure.thread_id == thread and failure.interrupted_turn == turn
        read.assert_called_once_with(tmp_path, 123, thread_id=thread, turn_id=turn)
    else:
        assert code == exit_code
        read.assert_not_called()


def test_manual_resume_alignment_warning(tmp_path, monkeypatch):
    thread = "019b0000-aaaa-7aaa-8aaa-aaaaaaaaaaaa"
    monkeypatch.setattr(runner, "_prepare_resume", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(runner, "log_note", Mock())
    warnings = []
    assert runner._prepare_manual_resume("/native", tmp_path, thread, True, warnings=warnings) is None
    assert len(warnings) == 1 and thread in warnings[0] and "未完成" in warnings[0]


def test_named_resume_still_targets_exact_home(tmp_path, monkeypatch):
    from codex_auto import cli

    home = tmp_path / ".multicodex" / "sample"
    home.mkdir(parents=True)
    monkeypatch.setattr(cli, "AUTO_DIR", tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / ".codex"))
    monkeypatch.setattr(runner, "resolve_real_codex", lambda _: "/fixture/codex")
    monkeypatch.setattr(runner, "should_wrap", lambda _: False)
    native = Mock(side_effect=SystemExit(0))
    monkeypatch.setattr(runner.os, "execve", native)
    with pytest.raises(SystemExit):
        runner.main(["--auto-home", "sample", "resume", "thread"])
    _, argv, env = native.call_args.args
    assert argv[1:] == ["resume", "thread"]
    assert env["CODEX_HOME"] == str(home)
    assert not (tmp_path / "settings.json").exists()
    assert runner.main(["--auto-home=../bad", "resume"]) == 2
    assert native.call_count == 1
    with pytest.raises(SystemExit):
        runner.main(["--auto-codex-help"])
    assert native.call_args.args[1][1:] == ["--help"]
