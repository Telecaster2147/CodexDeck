import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from codexdeck.cli import main as deck_main

from codex_auto import config_sync_cli, runner
from codexdeck_management.entrypoints import auto_menu


@pytest.fixture
def sync_backend(monkeypatch, tmp_path):
    plan = SimpleNamespace(
        homes=(".codex", "work"),
        changes={"work": {"tui.theme": "private theme", "tui.keymap": None}},
        conflicts={"model": (".codex", "work")},
        sources={"tui.theme": ".codex"},
        deletions={"model": ("work",)},
        baseline_changed=False,
    )
    backend = Mock(preferences=Mock(return_value=(False, ("ui", "presets", "keymap"))))
    backend.preview.return_value = plan
    monkeypatch.setattr(config_sync_cli, "AUTO_DIR", tmp_path)
    monkeypatch.setattr(config_sync_cli, "config_sync", backend)
    monkeypatch.setattr(runner, "prune_auto_log", Mock(side_effect=AssertionError("unexpected log write")))
    return backend


def test_preview_and_execute_via_both_entrypoints(sync_backend, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(sys, "argv", ["codex-a", "config-sync"])
    assert auto_menu() == 0
    sync_backend.preview.assert_called_once_with(tmp_path, ("ui", "presets", "keymap"), {})
    sync_backend.apply.assert_not_called()
    output = capsys.readouterr().out
    assert "预览" in output and "work · 设置 tui.theme · 来源 .codex" in output
    assert "work · 删除 tui.keymap" in output
    assert "model · 可选来源 .codex, work（删除）" in output
    assert "private theme" not in output and str(tmp_path) not in output

    assert deck_main([
        "auto", "config-sync", "-e", "--groups", "model, ui", "--resolve", "model=work",
        "--resolve", "tui.theme=.codex",
    ]) == 0
    sync_backend.preview.assert_called_with(tmp_path, ("model", "ui"), {"model": "work", "tui.theme": ".codex"})
    sync_backend.apply.assert_called_once_with(sync_backend.preview.return_value)
    sync_backend.save_preferences.assert_not_called()


def test_execute_records_baseline_even_without_config_writes(sync_backend):
    plan = sync_backend.preview.return_value
    plan.changes = {}
    plan.baseline_changed = True
    assert runner.main(["config-sync", "--execute"]) == 0
    sync_backend.apply.assert_called_once_with(plan)


def test_save_automatic_preferences_without_syncing(sync_backend, tmp_path, capsys):
    assert runner.main(["config-sync", "--auto", "on", "-e", "--groups", "agents"]) == 0
    sync_backend.save_preferences.assert_called_once_with(tmp_path, True, ("agents",))
    assert "选择 presets 组时可能复制私人预设" in capsys.readouterr().out
    sync_backend.preferences.return_value = (True, ("agents",))
    assert runner.main(["config-sync", "--auto", "off", "-e"]) == 0
    sync_backend.save_preferences.assert_called_with(tmp_path, False, ("agents",))
    sync_backend.preview.assert_not_called()
    sync_backend.apply.assert_not_called()


@pytest.mark.parametrize("args", [
    ["--auto", "on"], ["--groups", "ui,,model"], ["--resolve", "model=/private/home"],
    ["--resolve", "model=work", "--resolve", "model=.codex"],
])
def test_invalid_arguments_are_rejected_before_state_access(sync_backend, args, capsys):
    with pytest.raises(SystemExit) as error:
        runner.main(["config-sync", *args])
    assert error.value.code == 2
    sync_backend.preferences.assert_not_called()
    assert "/private/home" not in capsys.readouterr().err


def test_backend_errors_exclude_config_details(sync_backend, capsys):
    sync_backend.preview.side_effect = ValueError("/private/config.toml with secret value")
    assert runner.main(["config-sync"]) == 2
    output = capsys.readouterr().err
    assert "/private/config.toml" not in output and "secret value" not in output


def test_config_sync_help_does_not_open_state(sync_backend, capsys):
    with pytest.raises(SystemExit) as error:
        runner.main(["config-sync", "--help"])
    assert error.value.code == 0
    sync_backend.preferences.assert_not_called()
    output = capsys.readouterr().out
    assert all(flag in output for flag in ("--execute", "--groups", "--resolve", "--auto"))
    assert "全部受管 Home" in output and "私人预设" in output
