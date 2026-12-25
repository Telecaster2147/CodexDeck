"""Hot rotation reads shared preferences at each window's own quota interruption."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from unittest.mock import Mock, call

import pytest

from codex_auto import cli, config_ui, runner, session_sync, storage
from codex_auto.homes import HOME_SETTING, home_path
from codex_auto.quota_events import QuotaFailure
from codex_auto.rotation import RotationState
from codexdeck_management.homes import DefaultPlan, home_ref, set_default

THREADS = {
    ".codex": "019b0000-aaaa-7aaa-8aaa-aaaaaaaaaaaa",
    "b": "019b0000-bbbb-7bbb-8bbb-bbbbbbbbbbbb",
}
TIMEOUT = 10


@pytest.fixture
def hot_rotation(tmp_path, monkeypatch):
    directory = tmp_path / "auto"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_AUTO_DIR", str(directory))
    for kind in ("CACHE", "CONFIG", "DATA", "STATE"):
        monkeypatch.setenv(f"XDG_{kind}_HOME", str(tmp_path / kind.lower()))
    for key in ("CODEX_HOME", "CODEX_AUTO_HOME_GROUP", "CODEX_SQLITE_HOME", "XDG_RUNTIME_DIR"):
        monkeypatch.delenv(key, raising=False)
    for module in (cli, config_ui, storage):
        monkeypatch.setattr(module, "AUTO_DIR", directory)
    monkeypatch.setattr(runner, "RotationState", lambda: RotationState(directory))
    monkeypatch.setattr(runner.sys.stdin, "isatty", lambda: False)

    for name in ("b", "c", "d", "outside"):
        home = tmp_path / ".multicodex" / name
        home.mkdir(parents=True)
        for folder in ("sessions", "archived_sessions"):
            (home / folder).symlink_to(tmp_path / ".codex" / folder)
    for folder in ("sessions", "archived_sessions"):
        (tmp_path / ".codex" / folder).mkdir(parents=True)
    for thread in THREADS.values():
        (tmp_path / ".codex" / "sessions" / f"rollout-fixture-{thread}.jsonl").touch()

    state = RotationState(directory)
    state.set_group("work", [".codex", "b", "c", "d"])
    state.set_group("other", ["outside"])
    state.select("work")
    with cli.edit_settings(directory) as settings:
        settings.update({HOME_SETTING: ".codex", "CODEX_AUTO_SESSION_SYNC": "0"})

    requests = Mock()
    monkeypatch.setattr(session_sync, "request", requests)
    monkeypatch.setattr(runner, "can_resume", lambda *_: True)
    monkeypatch.setattr(runner, "_run_resume_tool", lambda *_args, **_kwargs: True)
    for method in ("refresh_rotation_quota", "schedule_expired_recheck", "recheck_expired"):
        monkeypatch.setattr(runner, method, Mock(side_effect=AssertionError(method)))
    return state, requests


def choose_default(directory, previous, target):
    plan = DefaultPlan(home_ref(target), previous)
    assert set_default(directory, plan, en=True) == f"Default set · {target}"


def test_windows_independently_follow_default_after_their_own_quota_failure(
    hot_rotation, tmp_path, monkeypatch,
):
    state, requests = hot_rotation
    directory = state.path.parent
    started = Barrier(3, timeout=TIMEOUT)
    fail_quota = {name: Event() for name in THREADS}
    first_opened, close_first = Event(), Event()
    resumed = {}

    def run(_binary, args, home, *, resume_goal, trust_source, on_thread_opened, **_kwargs):
        if resume_goal is None:
            started.wait()
            assert fail_quota[home.name].wait(TIMEOUT)
            return runner.EXHAUSTED, QuotaFailure(THREADS[home.name], tmp_path, None)
        source = trust_source.name
        assert args[-2:] == ["resume", THREADS[source]]
        assert resume_goal == THREADS[source]
        resumed[source] = home.name
        on_thread_opened()
        if source == ".codex":
            first_opened.set()
            assert close_first.wait(TIMEOUT)
        return 0, None

    def edit_preferences():
        state.set_group("work", [".codex", "b", "d", "c"])
        state.select("other")
        choose_default(directory, ".codex", "c")

    monkeypatch.setattr(runner, "_run_session", run)
    with ThreadPoolExecutor(max_workers=3) as pool:
        windows = {
            name: pool.submit(runner.run_rotation, "/fixture", [], name, "work")
            for name in THREADS
        }
        try:
            started.wait()
            pool.submit(edit_preferences).result(TIMEOUT)
            assert resumed == {}
            assert RotationState(directory).blocked == {}
            assert all(not window.done() for window in windows.values())
            assert requests.call_args_list == [call(home_path("c"))]

            fail_quota[".codex"].set()
            assert first_opened.wait(TIMEOUT)
            assert resumed == {".codex": "c"}
            assert RotationState(directory).blocked == {".codex": None}
            fail_quota["b"].set()
            assert windows["b"].result(TIMEOUT) == 0
            assert resumed == {".codex": "c", "b": "c"}
            assert not windows[".codex"].done()
        finally:
            close_first.set()
            for ready in fail_quota.values():
                ready.set()
        assert windows[".codex"].result(TIMEOUT) == 0
    assert cli.load_settings(directory)[HOME_SETTING] == "c"
    assert RotationState(directory).blocked == {".codex": None, "b": None}


@pytest.mark.parametrize(
    ("initial_default", "destination", "changes"),
    [
        (".codex", "b", ("d",)), (".codex", "b", ("d", ".codex")),
        (".codex", "b", (".codex",)), ("c", "c", ("d",)),
    ],
)
def test_open_callback_preserves_newer_default(
    hot_rotation, tmp_path, monkeypatch, initial_default, destination, changes,
):
    state, requests = hot_rotation
    directory = state.path.parent
    opening, finish_open = Event(), Event()
    if initial_default != ".codex":
        choose_default(directory, ".codex", initial_default)
        requests.reset_mock()

    def run(_binary, args, home, *, resume_goal, on_thread_opened, **_kwargs):
        if home.name == ".codex":
            return runner.EXHAUSTED, QuotaFailure(THREADS[".codex"], tmp_path, None)
        assert home.name == destination
        assert resume_goal == THREADS[".codex"]
        assert args[-2:] == ["resume", resume_goal]
        opening.set()
        assert finish_open.wait(TIMEOUT)
        on_thread_opened()
        return 0, None

    def edit_defaults():
        for previous, target in zip((initial_default, *changes[:-1]), changes, strict=True):
            choose_default(directory, previous, target)

    monkeypatch.setattr(runner, "_run_session", run)
    with ThreadPoolExecutor(max_workers=2) as pool:
        window = pool.submit(runner.run_rotation, "/fixture", [], ".codex", "work")
        try:
            assert opening.wait(TIMEOUT)
            assert cli.load_settings(directory)[HOME_SETTING] == initial_default
            pool.submit(edit_defaults).result(TIMEOUT)
        finally:
            finish_open.set()
        assert window.result(TIMEOUT) == 0
    assert cli.load_settings(directory)[HOME_SETTING] == changes[-1]
    assert requests.call_args_list == [call(home_path(name)) for name in (*changes, destination)]
