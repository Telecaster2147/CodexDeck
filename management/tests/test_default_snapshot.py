import fcntl

import pytest

from codex_auto import cli
from codex_auto.homes import HOME_SETTING
from codex_auto.storage import write_auto_config


@pytest.mark.parametrize("legacy_fallback", [False, True])
def test_rotation_writes_unchanged_default_to_xdg(tmp_path, monkeypatch, legacy_fallback):
    monkeypatch.delenv("CODEX_AUTO_DIR", raising=False)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "override"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    state = tmp_path / "state/codex-auto"
    config = tmp_path / "config/codex-auto"
    old_settings = {HOME_SETTING: "source", cli.ALIGN_NEW_HOME: "1"} if legacy_fallback else {}
    old_file = state / "settings.json"
    if legacy_fallback:
        write_auto_config(old_file, old_settings)
    snapshot = cli.load_default_home(state)
    assert snapshot.name == old_settings.get(HOME_SETTING)
    assert not config.exists() and not (state / "settings.lock").exists()

    assert cli.save_rotated_default(state, snapshot, source="source", target="next")
    assert cli.load_settings(state) == {**old_settings, HOME_SETTING: "next"}
    assert (config / "settings.json").stat().st_mode & 0o777 == 0o600
    if legacy_fallback:
        assert b'"source"' in old_file.read_bytes()
    else:
        assert not old_file.exists()


@pytest.mark.parametrize("saved", ["preferred", "outside", "next"])
def test_rotation_preserves_another_preference_or_an_already_selected_target(tmp_path, saved):
    file = tmp_path / "settings.json"
    write_auto_config(file, {HOME_SETTING: saved})
    snapshot = cli.load_default_home(tmp_path)
    inode = file.stat().st_ino
    assert not cli.save_rotated_default(tmp_path, snapshot, source="source", target="next")
    assert cli.load_settings(tmp_path) == {HOME_SETTING: saved}
    assert file.stat().st_ino == inode and not (tmp_path / "settings.lock").exists()


@pytest.mark.parametrize("choices", [("preferred",), ("preferred", "source")])
def test_rotation_preserves_concurrent_default_even_when_changed_back(tmp_path, choices):
    with cli.edit_settings(tmp_path) as settings:
        settings[HOME_SETTING] = "source"
    snapshot = cli.load_default_home(tmp_path)
    for choice in choices:
        with cli.edit_settings(tmp_path) as settings:
            settings[HOME_SETTING] = choice
    file = tmp_path / "settings.json"
    inode = file.stat().st_ino
    assert not cli.save_rotated_default(tmp_path, snapshot, source="source", target="next")
    assert cli.load_settings(tmp_path) == {HOME_SETTING: choices[-1]}
    assert file.stat().st_ino == inode


def test_snapshot_uses_the_version_of_the_file_actually_read(tmp_path, monkeypatch):
    file = tmp_path / "settings.json"
    write_auto_config(file, {HOME_SETTING: "source"})
    read = cli.json.load

    def replace_after_read(stream):
        settings = read(stream)
        write_auto_config(file, settings)
        return settings

    with monkeypatch.context() as capture:
        capture.setattr(cli.json, "load", replace_after_read)
        snapshot = cli.load_default_home(tmp_path)
    assert snapshot.name == "source"
    assert not cli.save_rotated_default(tmp_path, snapshot, source="source", target="next")
    assert cli.load_settings(tmp_path) == {HOME_SETTING: "source"}


def test_unset_default_snapshot_cannot_update_another_directory(tmp_path):
    directory = tmp_path / "first"
    other = tmp_path / "second"
    snapshot = cli.load_default_home(directory)
    assert not cli.save_rotated_default(other, snapshot, source="source", target="next")
    assert not directory.exists() and not other.exists()


def test_group_membership_is_locked_until_default_write_finishes(tmp_path, monkeypatch):
    from codex_auto.rotation import RotationState

    state = RotationState(tmp_path)
    with state.edit():
        state.groups["work"] = ["source", "next"]
    lock = state.path.with_suffix(".lock")

    def try_change_group():
        with lock.open("a") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def save(path, settings):
        with pytest.raises(BlockingIOError):
            try_change_group()
        write_auto_config(path, settings)

    monkeypatch.setattr(cli, "write_auto_config", save)
    snapshot = cli.load_default_home(tmp_path)
    assert cli.save_rotated_default(tmp_path, snapshot, source="source", target="next", group="work")
    try_change_group()


def test_cli_reselecting_current_default_overrides_in_flight_writeback(tmp_path, monkeypatch):
    from codex_auto import config_ui

    monkeypatch.setattr(config_ui, "AUTO_DIR", tmp_path)
    config_ui.save_settings({HOME_SETTING: "source"})
    snapshot = cli.load_default_home(tmp_path)
    config_ui.save_settings({HOME_SETTING: "source"})
    assert not cli.save_rotated_default(tmp_path, snapshot, source="source", target="next")
    assert cli.load_settings(tmp_path)[HOME_SETTING] == "source"
