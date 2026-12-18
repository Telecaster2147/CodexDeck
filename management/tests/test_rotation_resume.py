"""Resume model, trust, handoff and continuation."""

from __future__ import annotations

import pytest
from test_rotation import THREAD
from test_rotation import rotation as rotation

from codex_auto import runner
from codex_auto.quota_events import QuotaFailure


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
