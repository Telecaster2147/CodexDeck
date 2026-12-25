"""Selection is local to the interrupted window's launch group."""

from pathlib import Path

import pytest
from test_rotation import THREAD
from test_rotation import rotation as rotation

from codex_auto import cli, runner
from codex_auto.homes import HOME_SETTING, home_path
from codex_auto.quota_events import QuotaFailure
from codex_auto.rotation import RotationState


def save_default(directory, name):
    with cli.edit_settings(directory) as settings:
        settings[HOME_SETTING] = name


@pytest.fixture
def window(rotation, monkeypatch):
    directory = rotation.path.parent
    for name in ("d", "outside"):
        (directory / ".multicodex" / name).mkdir()
    rotation.set_group("work", [".codex", "b", "c", "d"])
    rotation.set_group("other", ["outside"])
    sessions = home_path(".codex") / "sessions"
    sessions.mkdir()
    (sessions / f"rollout-test-{THREAD}.jsonl").touch()
    for name in ("b", "c", "d", "outside"):
        (home_path(name) / "sessions").symlink_to(sessions)
    monkeypatch.setattr(runner, "_prepare_resume", lambda *a, **kw: True)
    monkeypatch.setattr(runner, "review_now", lambda *a: None)
    monkeypatch.setattr(runner, "sync_preferences", lambda *a: None)
    monkeypatch.setattr(runner.session_sync, "request", lambda *a: None)
    return directory


def run(monkeypatch, session, source=".codex"):
    monkeypatch.setattr(runner, "_run_session", session)
    return runner._rotate("fixture", [], source, "work", None)


def exhausted(turn="old", **kwargs):
    return runner.EXHAUSTED, QuotaFailure(THREAD, Path.home(), None, interrupted_turn=turn, **kwargs)


@pytest.mark.parametrize(("default", "expected"), [
    ("c", "c"), (".codex", "d"), (None, "d"), ("outside", "d"), ("gone", "d"),
])
def test_read_latest_saved_group_and_default_only_on_quota(window, monkeypatch, default, expected):
    calls = []

    def session(binary, args, home, **kwargs):
        calls.append(home.name)
        if len(calls) == 1:
            state = RotationState(window)
            state.set_group("work", ["b", ".codex", "d", "c"])
            state.select("other")
            save_default(window, "b")
            if default is not None:
                save_default(window, default)
            else:
                with cli.edit_settings(window) as settings:
                    settings.pop(HOME_SETTING)
            assert calls == [".codex"]
            return exhausted()
        kwargs["on_thread_opened"]()
        return 0, None

    assert run(monkeypatch, session) == 0
    assert calls == [".codex", expected]
    assert cli.load_settings(window)[HOME_SETTING] == (default if default in ("outside", "gone") else expected)


@pytest.mark.parametrize("mode", ["blocked", "unreadable", "rejected"])
def test_bad_default_falls_back_after_source_and_preserves_preference(window, monkeypatch, mode):
    calls = []

    def session(binary, args, home, **kwargs):
        calls.append(home.name)
        if home.name == ".codex":
            save_default(window, "c")
            if mode == "blocked":
                RotationState(window).mark_blocked("c", None)
            return exhausted()
        if home.name == "c":
            assert mode == "rejected"
            raise runner.ResumeRejected(THREAD)
        assert kwargs["trust_source"] == home_path(".codex")
        kwargs["on_thread_opened"]()
        return 0, None

    if mode == "unreadable":
        monkeypatch.setattr(runner, "_prepare_resume", lambda _, dest, *a, **kw: dest.name != "c")
    assert run(monkeypatch, session) == 0
    assert calls == ([".codex", "c", "b"] if mode == "rejected" else [".codex", "b"])
    assert cli.load_settings(window)[HOME_SETTING] == "c"
