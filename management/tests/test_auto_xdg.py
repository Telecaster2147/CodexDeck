import json

import pytest

from codex_auto import cli, config_ui
from codex_auto.constants import auto_directory, config_directory
from codex_auto.rotation import RotationState
from codexdeck_management import homes


@pytest.fixture
def roots(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CODEX_AUTO_DIR", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    state = tmp_path / "state/codex-auto"
    for module in (cli, config_ui):
        monkeypatch.setattr(module, "AUTO_DIR", state)
    return state, tmp_path / "config/codex-auto"


def test_cli_and_panel_share_settings_and_preserve_previous_format(roots):
    state, config = roots
    assert cli.load_settings() == {}
    assert not config.exists() and not state.exists()
    state.mkdir(parents=True)
    old = state / "settings.json"
    old.write_text('{"CODEX_AUTO_HOME":"one"}')
    assert cli.load_settings()["CODEX_AUTO_HOME"] == "one"
    assert not config.exists()
    config_ui.save_settings({"CODEX_AUTO_ACCOUNT_SWITCH": "0"})
    with homes.edit_settings(state) as values:
        assert values["CODEX_AUTO_HOME"] == "one"
        values["CODEX_AUTO_HOME"] = "two"
    assert cli.load_settings() == {"CODEX_AUTO_HOME": "two", "CODEX_AUTO_ACCOUNT_SWITCH": "0"}
    assert json.loads(old.read_bytes()) == {"CODEX_AUTO_HOME": "one"}
    assert (config / "settings.json").stat().st_mode & 0o777 == 0o600
    assert (state / "settings.lock").exists()
    (config / "settings.json").write_text("bad")
    with pytest.raises(ValueError):
        cli.load_settings()


def test_explicit_xdg_and_personal_directory_precedence(roots, tmp_path, monkeypatch):
    state, config = roots
    legacy = tmp_path / "bin/.codex-auto"
    legacy.mkdir(parents=True)
    assert auto_directory() == state and config_directory(state) == config
    monkeypatch.setenv("CODEX_AUTO_DIR", str(state))
    assert auto_directory() == config_directory(state) == state
    monkeypatch.delenv("CODEX_AUTO_DIR")
    monkeypatch.setenv("XDG_STATE_HOME", "./wrong")
    monkeypatch.setenv("XDG_CONFIG_HOME", "~/wrong")
    assert auto_directory() == config_directory(legacy) == legacy
    legacy.rmdir()
    assert auto_directory() == tmp_path / ".local/state/codex-auto"
    assert config_directory(auto_directory()) == tmp_path / ".config/codex-auto"


def test_old_group_file_survives_failed_migration_and_quotas_stay_in_state(roots):
    state, config = roots
    state.mkdir(parents=True)
    path = state / "home-rotation.json"
    old = {"groups": {"team": ["one"]}, "selected": "team", "auto_join": ["team"],
           "blocked": {"one": None}}
    path.write_text(json.dumps(old))
    rotation = RotationState(state)
    assert rotation.groups == old["groups"] and not config.exists()
    config.parent.mkdir()
    config.touch()
    with pytest.raises(OSError):
        rotation.clear_block("one")
    assert json.loads(path.read_bytes()) == old
    config.unlink()
    rotation.clear_block("one")
    group_file = config / "groups.json"
    saved = json.loads(group_file.read_bytes())
    assert set(saved) == {"groups", "auto_join", "selected"}
    assert not set(saved).intersection(json.loads(path.read_bytes()))
    before = group_file.stat().st_ino
    rotation.mark_blocked("two", None)
    assert group_file.stat().st_ino == before
    with rotation.edit():
        rotation.groups["team"].append("two")
    reloaded = RotationState(state)
    assert reloaded.selected == "team" and reloaded.auto_join == {"team"}
    assert reloaded.groups == {"team": ["one", "two"]} and reloaded.blocked == {"two": None}


def test_single_directory_override_keeps_original_combined_format(roots, monkeypatch):
    state, config = roots
    monkeypatch.setenv("CODEX_AUTO_DIR", str(state))
    rotation = RotationState(state)
    with rotation.edit():
        rotation.groups["team"] = ["one"]
        rotation.set_quota_marker("one", blocked=True, until=None)
    data = json.loads(rotation.path.read_bytes())
    assert data["groups"] == {"team": ["one"]} and data["blocked"] == {"one": None}
    assert not config.exists()
