import json
import os
import time
import tomllib
import unicodedata

import pytest

from codex_auto import cli, config_ui


@pytest.fixture
def config_home(tmp_path, monkeypatch):
    for key in list(os.environ):
        if key.startswith("CODEX_AUTO_"):
            monkeypatch.delenv(key)
    for module in (cli, config_ui):
        monkeypatch.setattr(module, "AUTO_DIR", tmp_path)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: False)
    return tmp_path


def run_menu(monkeypatch, home, *choices):
    values = iter(choices)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(values))
    return config_ui.run_config(home)


def test_switches_persist_and_preserve_other_settings(config_home, monkeypatch):
    config_ui.save_settings({"CODEX_AUTO_ACCOUNT_GROUP": "g-plus"})
    assert run_menu(monkeypatch, config_home, "1", "q") == 0
    assert not cli.parse_wrapper_args([])[0]["account_switch"]
    assert config_ui.load_settings()["CODEX_AUTO_ACCOUNT_GROUP"] == "g-plus"


def test_environment_override_is_visible(config_home, monkeypatch, capsys):
    monkeypatch.setenv("CODEX_AUTO_ACCOUNT_SWITCH", "1")
    assert run_menu(monkeypatch, config_home, "1", "q") == 0
    assert config_ui.load_settings()["CODEX_AUTO_ACCOUNT_SWITCH"] == "0"
    assert cli.parse_wrapper_args([])[0]["account_switch"]
    assert "环境变量仍有覆盖" in capsys.readouterr().out


@pytest.mark.parametrize("width", [60, 80])
def test_panel_fits_small_terminals(config_home, monkeypatch, capsys, width):
    monkeypatch.setattr(
        config_ui.shutil, "get_terminal_size", lambda fallback: os.terminal_size((width, 24))
    )
    assert run_menu(monkeypatch, config_home, "q") == 0
    output = capsys.readouterr().out
    assert len(output.splitlines()) <= 24
    for line in output.splitlines():
        cells = sum(
            0
            if unicodedata.combining(char)
            else 2
            if unicodedata.east_asian_width(char) in {"W", "F"}
            else 1
            for char in line
        )
        assert cells < width
    assert "选择轮换组" in output
    assert "模型池" not in output


def test_home_picker_displays_one_batch_time(config_home, monkeypatch, capsys):
    from codex_auto.storage import write_auto_config

    monkeypatch.setenv("HOME", str(config_home))
    default = config_home / ".codex"
    default.mkdir()
    (config_home / ".multicodex" / "peer").mkdir(parents=True)
    write_auto_config(config_home / "quota-query.json", {
        "finished_at": 1797010000, "scope": "rotation", "confirmed": 1, "total": 2,
    })
    monkeypatch.setattr("builtins.input", lambda _prompt: "")
    assert config_ui.run_home_picker(default) == 0
    output = capsys.readouterr().out
    assert output.count("上次额度查询") == 1
    assert "轮换组复查 · 已确认 1/2" in output
    assert "当前 · .codex" in output and "peer" in output
    assert str(default) not in output


def test_home_picker_displays_colored_local_quota_and_expires_it(config_home, monkeypatch, capsys):
    from codex_auto.rotation import RotationState

    monkeypatch.setenv("HOME", str(config_home))
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    default = config_home / ".codex"
    default.mkdir()
    (config_home / ".multicodex" / "fresh").mkdir(parents=True)
    (config_home / ".multicodex" / "unknown").mkdir()
    state = RotationState(config_home)
    until = int(time.time()) + 3600
    state.mark_blocked(".codex", until)
    state.mark_blocked("unknown", None)
    assert run_menu(monkeypatch, default, "6", "", "q") == 0
    output = capsys.readouterr().out
    assert ".codex（当前） \033[31m[不可用 · 刷新 " in output
    assert "fresh \033[32m[可用]" in output
    assert "unknown \033[31m[不可用 · 恢复时间未知]" in output
    monkeypatch.setattr(config_ui.time, "time", lambda: until)
    assert run_menu(monkeypatch, default, "6", "", "q") == 0
    assert ".codex（当前） \033[31m[到期待查]" in capsys.readouterr().out


def test_unreadable_settings_are_not_overwritten(config_home):
    path = config_home / "settings.json"
    path.write_text("[]")
    with pytest.raises(ValueError):
        config_ui.save_settings({"CODEX_AUTO_ACCOUNT_SWITCH": "0"})
    assert json.loads(path.read_text()) == []


def test_create_and_switch_home_preserves_isolation(config_home, monkeypatch):
    monkeypatch.setenv("HOME", str(config_home))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    default = config_home / ".codex"
    default.mkdir()
    (default / "config.toml").write_text(
        'model = "original"\n'
        'sqlite_home = "/private/main"\n'
        'forced_chatgpt_workspace_id = "private-workspace"\n'
        '[tui]\nstatus_line = ["thread-title"]\n'
        '[mcp_servers.example]\nargs = ["--token", "private-token"]\n'
        '[model_providers.example]\nexperimental_bearer_token = "private-token"\n'
    )
    (default / "auth.json").write_text("original")
    assert run_menu(monkeypatch, default, "6", "n", "work", "q") == 0
    selected = config_home / ".multicodex" / "work"
    assert config_ui.load_settings()["CODEX_AUTO_HOME"] == "work"
    assert {path.name for path in selected.iterdir()} == {
        "config.toml", "AGENTS.md", "sessions", "archived_sessions",
    }
    for folder in ("sessions", "archived_sessions"):
        assert (selected / folder).is_symlink()
        assert (selected / folder).resolve() == default / folder
    guidance = (selected / "AGENTS.md").read_text()
    assert '--dest "$HOME/.agents/skills"' in guidance
    assert tomllib.loads((selected / "config.toml").read_text()) == {
        "model": "original",
        "tui": {"status_line": ["thread-title"]},
        "check_for_update_on_startup": False,
        "notice": {"hide_rate_limit_model_nudge": True},
    }
    assert (selected / "config.toml").stat().st_mode & 0o777 == 0o600
    assert (selected.stat().st_mode & 0o777) == 0o700
    assert run_menu(monkeypatch, selected, "6", "1", "q") == 0
    assert config_ui.load_settings()["CODEX_AUTO_HOME"] == ".codex"
    assert (default / "auth.json").read_text() == "original"


def test_delete_selected_home_preserves_shared_sessions(config_home, monkeypatch):
    from codex_auto import homes

    monkeypatch.setenv("HOME", str(config_home))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setattr(homes, "codex_home_in_use", lambda home: None)
    default = config_home / ".codex"
    sessions = default / "sessions"
    sessions.mkdir(parents=True)
    rollout = sessions / "rollout.jsonl"
    rollout.write_text("shared")
    child = homes.create_home("work")
    assert (child / "sessions").resolve() == sessions
    (child / "auth.json").write_text("fixture")
    config_ui.save_settings({homes.HOME_SETTING: "work"})

    assert run_menu(monkeypatch, child, "6", "d", "work", "q", "q") == 0
    assert child.is_dir()
    assert run_menu(monkeypatch, child, "6", "d", "work", "2", "work", "q") == 0
    assert not child.exists()
    assert rollout.read_text() == "shared"
    assert config_ui.load_settings()[homes.HOME_SETTING] == homes.DEFAULT_HOME


def test_delete_home_refuses_active_and_default_homes(config_home, monkeypatch):
    from codex_auto import homes, processes

    monkeypatch.setenv("HOME", str(config_home))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    child = homes.create_home("work")
    fake_process = config_home / "proc/321"
    fake_process.mkdir(parents=True)
    (fake_process / "comm").write_text("codex\n")
    (fake_process / "cmdline").write_bytes(b"codex\0app-server\0")
    (fake_process / "environ").write_bytes(os.fsencode(f"CODEX_HOME={child}") + b"\0")
    monkeypatch.setattr(
        homes,
        "codex_home_in_use",
        lambda home: processes.codex_home_in_use(home, fake_process.parent),
    )
    with pytest.raises(ValueError, match="PID 321"):
        homes.delete_home("work")
    with pytest.raises(ValueError, match="默认 Home"):
        homes.delete_home(".codex")
    monkeypatch.setattr(homes, "home_path", lambda name: child)
    with pytest.raises(ValueError, match="默认 Home"):
        homes.delete_home("work")
    assert child.is_dir()


def test_edit_and_select_home_group(config_home, monkeypatch):
    from codex_auto.homes import create_home
    from codex_auto.rotation import RotationState

    monkeypatch.setenv("HOME", str(config_home))
    create_home("work")
    create_home("backup")
    assert (
        run_menu(
            monkeypatch,
            config_home / ".codex",
            "3",
            "primary",
            "1,3,2",
            "",
            "2",
            "primary",
            "3",
            "primary",
            "r",
            "3,1",
            "",
            "q",
        )
        == 0
    )
    state = RotationState(config_home)
    assert state.selected == "primary"
    assert state.members("primary") == ["backup", ".codex"]
    assert run_menu(monkeypatch, config_home / ".codex", "3", "primary", "d", "primary", "q") == 0
    state.load()
    assert state.selected is None and not state.groups


def test_new_home_disables_quota_model_nudge_without_main_config(config_home, monkeypatch):
    from codex_auto.homes import create_home

    monkeypatch.setenv("HOME", str(config_home))
    child = create_home("work")
    assert tomllib.loads((child / "config.toml").read_text()) == {
        "check_for_update_on_startup": False,
        "notice": {"hide_rate_limit_model_nudge": True},
    }


def test_incremental_edit_and_new_home_membership(config_home, monkeypatch):
    from codex_auto.homes import create_home
    from codex_auto.rotation import RotationState

    monkeypatch.setenv("HOME", str(config_home))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    default = config_home / ".codex"
    default.mkdir()
    for name in ("a", "b", "c", "d"):
        create_home(name)
    state = RotationState(config_home)
    state.set_group("valid", ["b", ".codex"])
    state.select("valid")
    assert run_menu(monkeypatch, default, "3", "valid", "+5,3", "-2,3", "m2 1", "s1 2",
                    "u", "+1", "-9", "t", "", "q") == 0
    state.load()
    assert state.members("valid") == ["a", "b"]
    assert state.auto_join == {"valid"}
    assert run_menu(monkeypatch, default, "3", "valid", "a", "t", "q", "q") == 0
    state.load()
    assert state.members("valid") == ["a", "b"] and state.auto_join == {"valid"}
    assert run_menu(monkeypatch, default, "6", "n", "fresh", "q") == 0
    state.load()
    assert state.members("valid") == ["a", "b", "fresh"]
    assert run_menu(monkeypatch, default, "3", "valid", "a", "t", "", "q") == 0
    state.load()
    assert state.members("valid") == ["a", "b", "fresh", ".codex", "c", "d"]
    assert not state.auto_join
    assert run_menu(monkeypatch, default, "6", "n", "extra", "", "6", "n", "skip", "n", "q") == 0
    state.load()
    assert state.members("valid")[-1] == "extra" and "skip" not in state.members("valid")


def test_group_concurrent_edits_and_cleanup(config_home, monkeypatch):
    from codex_auto.homes import create_home
    from codex_auto.rotation import RotationState

    monkeypatch.setenv("HOME", str(config_home))
    create_home("one")
    state = RotationState(config_home)
    state.set_group("work", ["one"], auto_join=True)
    state.select("work")
    stale = RotationState(config_home)
    create_home("two")
    state.register_home("two")
    with pytest.raises(ValueError, match="另一个窗口"):
        stale.set_group("work", [".codex"])
    state.load()
    assert state.members("work") == ["one", "two"]
    state.forget_home("one")
    state.forget_home("two")
    state.load()
    assert not state.groups and not state.auto_join and state.selected is None


def test_delete_aborts_when_history_cannot_be_preserved(config_home, monkeypatch):
    from unittest.mock import Mock

    from codex_auto import homes

    monkeypatch.setenv("HOME", str(config_home))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setattr(homes, "codex_home_in_use", lambda home: None)
    child = homes.create_home("work")
    (child / "thread_history_1.sqlite").touch()
    run = Mock(return_value=homes.subprocess.CompletedProcess([], 2, "", "历史冲突"))
    monkeypatch.setattr(homes.subprocess, "run", run)
    with pytest.raises(ValueError, match="历史冲突"):
        homes.delete_home("work")
    assert child.is_dir()
    assert run.call_args.args[0] == [
        homes.sys.executable, "-m", "codexdeck_management.sessions",
        "--codex-home", str(child), "preserve-home",
    ]


def test_new_home_rejects_redirected_main_library(config_home, monkeypatch):
    from codex_auto import homes

    monkeypatch.setenv("HOME", str(config_home))
    primary = config_home / ".codex"
    primary.mkdir()
    (primary / "sessions").symlink_to(config_home)
    with pytest.raises(ValueError, match="实际目录"):
        homes.create_home("work")
    assert not (config_home / ".multicodex/work").exists()


def test_home_display_uses_short_names_even_with_full_quota(config_home, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(config_home))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setenv("COLUMNS", "80")
    (config_home / ".codex").mkdir()
    home = config_home / ".multicodex" / "sample"
    home.mkdir(parents=True)
    reset = int(time.time()) + 1800
    window = {"reset": reset, "used": 20}
    (config_home / "home-wake.json").write_text(json.dumps({
        "sample": {"status": {"short": window, "week": window}},
    }))
    assert run_menu(monkeypatch, home, "6", "d", "sample", "2", "", "q") == 0
    output = capsys.readouterr().out
    assert "1 归档保留（推荐，可手动恢复） · 2 彻底删除（不可撤销）" in output
    assert "新建、切换或删除 Home   sample" in output
    assert "当前 · sample" in output and "sample（当前）" in output
    assert "将永久删除子 Home · sample" in output and home.is_dir()
    assert "5h 剩 80% · 周 剩 80%" in output
    assert str(config_home) not in output


def test_deleting_selected_group_clears_saved_selection(config_home, monkeypatch):
    from codex_auto.homes import create_home
    from codex_auto.rotation import RotationState

    monkeypatch.setenv("HOME", str(config_home))
    create_home("one")
    state = RotationState(config_home)
    state.set_group("work", ["one"], auto_join=True)
    state.set_group("other", [".codex"], auto_join=True)
    state.select("work")
    assert state.deletion_groups("one") == (("work",), ("work",))
    state.delete_group("work")
    reloaded = RotationState(config_home)
    assert reloaded.selected is None
    assert reloaded.groups == {"other": [".codex"]}
    assert reloaded.auto_join == {"other"}


def test_archive_is_a_separate_explicit_cli_choice(config_home, monkeypatch):
    from codex_auto import homes

    monkeypatch.setenv("HOME", str(config_home))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setattr(homes, "codex_home_in_use", lambda home: None)
    child = homes.create_home("work")
    (child / "auth.json").write_text("fixture")
    assert run_menu(monkeypatch, child, "6", "d", "work", "1", "work", "q") == 0
    assert not child.exists()
    assert (child.parent / ".retired/work/home/auth.json").read_text() == "fixture"


def test_new_home_alignment_is_opt_in_and_failures_do_not_register(config_home, monkeypatch):
    from codex_auto import homes
    from codex_auto.rotation import RotationState
    from codexdeck_management import home_alignment

    monkeypatch.setenv("HOME", str(config_home))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setattr(cli, "resolve_real_codex", lambda _: "/fixture")
    calls = []

    def initialize(target, primary, binary):
        calls.append(target)
        assert target.name.startswith(".creating-")
        assert primary == config_home / ".codex"
        if len(calls) == 1:
            raise RuntimeError("fixture error")
        (target / "fixture-index").touch()

    monkeypatch.setattr(home_alignment, "initialize", initialize)
    assert not cli.align_new_home()
    assert run_menu(monkeypatch, config_home / ".codex", "6", "n", "plain", "q") == 0
    assert not calls
    state = RotationState(config_home)
    state.set_group("work", ["plain"], auto_join=True)
    assert run_menu(monkeypatch, homes.home_path("plain"), "7", "q") == 0
    assert cli.align_new_home()
    assert run_menu(monkeypatch, homes.home_path("plain"), "6", "n", "failed", "q") == 2
    assert "failed" not in homes.list_homes() and not calls[0].exists()
    assert cli.load_settings()[homes.HOME_SETTING] == "plain"
    assert RotationState(config_home).groups["work"] == ["plain"]
    assert run_menu(monkeypatch, homes.home_path("plain"), "6", "n", "ready", "q") == 0
    assert (homes.home_path("ready") / "fixture-index").exists()
    assert RotationState(config_home).groups["work"] == ["plain", "ready"]
    assert run_menu(monkeypatch, homes.home_path("ready"), "7", "q") == 0
    assert not cli.align_new_home()


def test_fit_exact_width_narrow_divider_empty_states_and_draft_guard(config_home, monkeypatch, capsys):
    assert config_ui.fit("abcdefghijklmnop", 16) == "abcdefghijklmnop"
    assert config_ui.fit("中文", 4) == "中文"
    assert config_ui.fit("中文a", 4) == "中…"
    assert config_ui.fit("abc", 1) == "…"
    assert config_ui.fit("abc", 0) == ""

    monkeypatch.setenv("HOME", str(config_home))
    (config_home / ".codex").mkdir()
    monkeypatch.setattr(
        config_ui.shutil, "get_terminal_size", lambda fallback: os.terminal_size((50, 24))
    )
    # Option 2 (no groups) and Option 4 (no blocked Homes) return clean empty notices without hanging;
    # Option 3 new unsaved draft pressing 'd' stays in editor instead of silently discarding.
    assert run_menu(monkeypatch, config_home / ".codex", "2", "4", "3", "draft", "d", "q", "q") == 0
    output = capsys.readouterr().out
    assert "──…" not in output
    assert "暂无轮换组" in output
    assert "暂无受限 Home" in output
    assert "尚未保存" in output


def test_recovery_policy_menu_is_independent(config_home, monkeypatch, capsys):
    from codex_auto.recovery_policy import RecoveryPolicy, load_policy

    assert load_policy(config_home) == RecoveryPolicy()
    config_ui.save_settings({"CODEX_AUTO_ACCOUNT_SWITCH": "0"})
    assert run_menu(monkeypatch, config_home, "9", "2", "1", "", "q") == 0
    assert load_policy(config_home) == RecoveryPolicy(resume_persistent=False, allow_downgrade=True)
    assert cli.load_settings(config_home)["CODEX_AUTO_ACCOUNT_SWITCH"] == "0"

    from codex_auto.rotation import RotationState
    from codex_auto.show import show_config

    show_config(config_home, RotationState(config_home))
    output = capsys.readouterr().out
    assert "Persistent 自动续跑  关" in output
    assert "允许非 Persistent 降级续跑  开" in output
