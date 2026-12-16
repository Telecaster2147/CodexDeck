import subprocess
import threading

import pytest
from test_rotation import THREAD, rotation, shared_rollout  # noqa: F401

from codex_auto import runner
from codex_auto.quota_events import QuotaFailure
from codexdeck_management import sessions


@pytest.mark.usefixtures("rotation")
def test_global_contention_stops_once_instead_of_exhausting_candidates(monkeypatch, capsys, tmp_path):
    shared_rollout()
    attempts = []
    monkeypatch.setattr(runner, "_run_session", lambda *a, **kw: (
        runner.EXHAUSTED, QuotaFailure(THREAD, tmp_path, None)))
    monkeypatch.setattr(runner, "can_resume", lambda *a: False)
    monkeypatch.setattr(runner, "review_now", lambda *a: None)
    monkeypatch.setattr(runner, "sync_project_trust", lambda *a: None)

    def busy(command, **kw):
        attempts.append(command)
        return subprocess.CompletedProcess(command, 75, stdout="busy")

    monkeypatch.setattr(runner.subprocess, "run", busy)
    assert runner.run_rotation("/codex", [], ".codex", "work") == 75
    assert len(attempts) == 1
    output = capsys.readouterr().err
    assert "维护" in output and "均无法恢复" not in output


def test_short_contention_waits_for_same_lock(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    held, release = threading.Event(), threading.Event()

    def owner():
        with sessions.session_changes():
            held.set()
            release.wait(2)

    thread = threading.Thread(target=owner)
    thread.start()
    assert held.wait(2)
    with pytest.raises(RuntimeError, match="正在运行"), sessions.session_changes():
        pass
    threading.Timer(0.05, release.set).start()
    with sessions.session_changes(wait=1):
        assert release.is_set()
    thread.join()


def test_internal_busy_exit_does_not_change_public_cli(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CODEXDECK_RESUME_TOOL", raising=False)
    monkeypatch.setattr(sessions.time, "monotonic", iter([0, 40, 60, 120, 150]).__next__)
    with sessions.session_changes():
        assert sessions.main(["align", "-e"]) == 2
        monkeypatch.setenv("CODEXDECK_RESUME_TOOL", "1")
        assert sessions.main(["align", "-e"]) == 75
