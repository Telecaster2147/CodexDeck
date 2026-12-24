import fcntl

import pytest

from codex_auto import cli, config_ui, sync_settings
from codex_auto.homes import HOME_SETTING
from codex_auto.rotation import RotationState
from codexdeck_management.homes import DefaultPlan, home_ref, set_default


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    directory = tmp_path / "state"
    monkeypatch.setenv("CODEX_AUTO_DIR", str(directory))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    for module in (cli, config_ui, sync_settings):
        monkeypatch.setattr(module, "AUTO_DIR", directory)
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".multicodex" / "peer").mkdir(parents=True)
    return directory


def test_sync_defaults_on_and_persists_changes(workspace):
    assert sync_settings.enabled(workspace)
    assert not workspace.exists()
    with cli.edit_settings(workspace) as settings:
        settings["CODEX_AUTO_ACCOUNT_SWITCH"] = "0"
    assert sync_settings.toggle(workspace) is False
    assert not sync_settings.enabled(workspace)
    sync_settings.set_enabled(workspace, True)
    assert sync_settings.enabled(workspace)
    assert cli.load_settings(workspace)["CODEX_AUTO_ACCOUNT_SWITCH"] == "0"


def test_status_is_read_only_and_check_forces_refresh(workspace, monkeypatch, capsys):
    from codex_auto import session_sync

    calls = []
    monkeypatch.setattr(session_sync, "refresh", lambda home, *, force: calls.append((home, force)) or True)
    assert sync_settings.cli(["status"]) == 0
    output = capsys.readouterr().out
    assert "待同步 0" in output
    assert "其他账号的会话" in output
    assert not workspace.exists()
    assert sync_settings.cli(["off"]) == 0
    assert not sync_settings.enabled(workspace)
    assert not calls
    assert sync_settings.cli(["check"]) == 0
    assert calls == [(workspace.parent / ".codex", True)]
    monkeypatch.setattr(session_sync, "refresh", lambda *_, **kw: False)
    assert sync_settings.cli(["check"]) == 2


def test_menu_toggles_the_same_setting(workspace, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    choices = iter(("8", "q"))
    monkeypatch.setattr("builtins.input", lambda *_: next(choices))
    assert config_ui.run_config(workspace.parent / ".codex") == 0
    output = capsys.readouterr().out
    assert "已关闭自动会话同步" in output
    assert "其他账号的会话" in output
    assert sync_settings.cli(["on"]) == 0
    assert "其他账号的会话" in capsys.readouterr().out
    assert sync_settings.cli(["off"]) == 0
    assert not sync_settings.enabled(workspace)


@pytest.mark.parametrize("panel", [True, False])
def test_default_change_requests_sync_after_unlock(workspace, monkeypatch, panel):
    from codex_auto import session_sync

    target = workspace.parent / ".multicodex/peer"
    calls = []

    def request(home):
        with (workspace / "settings.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            assert cli.load_settings(workspace)[HOME_SETTING] == "peer"
        calls.append(home)

    monkeypatch.setattr(session_sync, "request", request)
    if panel:
        set_default(workspace, DefaultPlan(home_ref("peer"), ".codex"))
    else:
        menu = config_ui.Panel()
        monkeypatch.setattr(menu, "read", lambda *_: "2")
        selected, _ = config_ui.select_home(menu, workspace.parent / ".codex", RotationState(workspace))
        assert selected == target
    assert calls == [target]
