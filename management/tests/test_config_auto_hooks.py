from pathlib import Path

import pytest

from codex_auto import cli, config_sync, config_ui, runner
from codex_auto.rotation import RotationState


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    for key in ("CODEX_HOME", "CODEX_AUTO_HOME", "CODEX_AUTO_HOME_GROUP", "CODEX_AUTO_DIR"):
        monkeypatch.delenv(key, raising=False)
    main = tmp_path / ".codex"
    other = tmp_path / ".multicodex" / "second"
    main.mkdir()
    other.mkdir(parents=True)
    (other / "config.toml").write_text('[tui.presets.2]\ninput = "/status"\n')
    state = RotationState(tmp_path / "state")
    state.set_group("demo", [".codex", "second"])
    state.select("demo")
    monkeypatch.setattr(runner, "RotationState", lambda: RotationState(state.path.parent))
    config_sync.save_preferences(state.path.parent, True, ("presets",))
    return state, main / "config.toml", other / "config.toml"


def test_use_syncs_after_selecting_an_existing_home(workspace, monkeypatch):
    state, main, _ = workspace
    monkeypatch.setattr(config_ui, "save_settings", lambda *_: None)
    panel = config_ui.Panel()
    monkeypatch.setattr(panel, "read", lambda *_: "2")
    target, _ = config_ui.select_home(panel, main.parent, state)
    assert target.name == "second"
    assert "/status" in main.read_text()


def test_interactive_launch_merges_before_starting_native_client(workspace, monkeypatch):
    state, main, _ = workspace
    monkeypatch.setattr(cli, "AUTO_DIR", state.path.parent)
    monkeypatch.setattr(runner, "prune_auto_log", lambda: None)
    monkeypatch.setattr(runner, "resolve_real_codex", lambda _: "native")
    monkeypatch.setattr(runner, "should_wrap", lambda _: True)

    def launch(binary, args, current, group):
        assert "/status" in main.read_text()
        return 0

    monkeypatch.setattr(runner, "run_rotation", launch)
    assert runner.main(["resume"]) == 0


def test_automatic_rotation_observes_changes_since_launch(workspace, monkeypatch):
    from codex_auto.quota_events import QuotaFailure

    state, main, other = workspace
    config_sync.automatic(state.path.parent)
    monkeypatch.setattr(runner, "pending_rechecks", lambda *_: [])
    calls = []

    def session(binary, args, home, **options):
        calls.append(home)
        if len(calls) == 1:
            main.write_text('[tui.presets.2]\ninput = "/model"\n')
            return runner.EXHAUSTED, QuotaFailure("demo", Path.cwd(), None)
        assert "/model" in other.read_text()
        return 0, None

    monkeypatch.setattr(runner, "_run_session", session)
    monkeypatch.setattr(runner, "_record_exit_quota", lambda *_: None)
    monkeypatch.setattr(runner, "_resume_args", lambda *_: ["resume", "demo"])
    monkeypatch.setattr(runner, "_prepare_resume", lambda *a, **kw: True)
    monkeypatch.setattr(runner, "_compatible_model", lambda *a, **kw: None)
    monkeypatch.setattr(runner, "review_now", lambda *_: None)
    monkeypatch.setattr(runner, "log_note", lambda *_: None)
    assert runner._rotate("fixture", [], ".codex", "demo", None) == 0
    assert calls == [main.parent, other.parent]


def test_xdg_separates_preferences_and_baseline(workspace, monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "conf"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "data"))
    directory = tmp_path / "data/codex-auto"
    config_sync.save_preferences(directory, True, ("presets",))
    config_sync.automatic(directory)
    assert (tmp_path / "conf/codex-auto/config-sync.json").is_file()
    assert (directory / "config-sync-baseline.json").is_file()
    assert not (directory / "config-sync.json").exists()
