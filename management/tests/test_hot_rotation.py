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


@pytest.mark.parametrize("work", [False, True])
def test_only_real_work_rearms_rotation_and_the_single_recheck(window, monkeypatch, work):
    state = RotationState(window)
    state.set_group("work", [".codex", "b"])
    calls, checks = [], []

    def recheck(binary, state, group, order):
        checks.append(tuple(order))
        state.clear_block(order[0])
        return {order[0]}

    def session(binary, args, home, **options):
        calls.append(home.name)
        if len(calls) > 1:
            options["on_thread_opened"]()
        if len(calls) == 6:
            assert work
            return 0, None
        # Even a fresh turn ID and successful open are insufficient on their own.
        return exhausted(f"turn-{len(calls)}", progressed=work)

    monkeypatch.setattr(runner, "_recheck_rotation_members", recheck)
    assert run(monkeypatch, session) == (0 if work else runner.EXHAUSTED)
    assert calls == ([".codex", "b"] * 3 if work else [".codex", "b"])
    assert checks == ([(".codex",), ("b",)] * 2 if work else [])


def test_manual_clear_on_already_tried_home_does_not_mask_recoverable_peer(window, monkeypatch):
    state = RotationState(window)
    state.set_group("work", [".codex", "b", "c"])
    state.mark_blocked("c", None)
    calls = []

    def session(binary, args, home, **options):
        calls.append(home.name)
        if home.name == "b":
            state.clear_block(".codex")
        if len(calls) < 3:
            return exhausted()
        return 0, None

    def refresh(binary, live, names, *, group):
        assert group == "work"
        assert names == ["c"]
        live.clear_block("c")
        return {"c"}

    monkeypatch.setattr(runner, "refresh_rotation_quota", refresh)
    assert run(monkeypatch, session) == 0
    assert calls == [".codex", "b", "c"]


def test_single_home_does_not_probe_or_restart_its_own_quota_failure(window, monkeypatch):
    RotationState(window).set_group("work", [".codex"])
    calls = []

    def session(binary, args, home, **options):
        calls.append(home.name)
        return exhausted()

    monkeypatch.setattr(runner, "_recheck_rotation_members", lambda *_: pytest.fail("no peers"))
    assert run(monkeypatch, session) == runner.EXHAUSTED
    assert calls == [".codex"]


def test_recovered_previously_failed_candidate_can_return_after_progress(window, monkeypatch):
    calls, attempted = [], []

    def prepare(binary, destination, failure, **kwargs):
        attempted.append(destination.name)
        return len(attempted) != 1

    def session(binary, args, home, **options):
        calls.append(home.name)
        if len(calls) == 1:
            return exhausted()
        options["on_thread_opened"]()
        if len(calls) == 2:
            assert home.name == "c"
            save_default(window, "b")
            return exhausted("later", progressed=True)
        return 0, None

    monkeypatch.setattr(runner, "_prepare_resume", prepare)
    assert run(monkeypatch, session) == 0
    assert attempted == ["b", "c", "b"]
    assert calls == [".codex", "c", "b"]


def test_recovered_source_uses_new_position_after_earlier_interruptions(window, monkeypatch):
    calls = []

    def session(binary, args, home, **options):
        calls.append(home.name)
        if len(calls) == 1:
            return exhausted()
        options["on_thread_opened"]()
        if len(calls) == 2:
            state = RotationState(window)
            state.clear_block(".codex")
            state.set_group("work", ["b", ".codex", "c", "d"])
            return exhausted("second", progressed=True)
        return 0, None

    assert run(monkeypatch, session) == 0
    assert calls == [".codex", "b", ".codex"]


@pytest.mark.parametrize(("change", "expected"), [
    ("default", "d"), ("order", "c"), ("blocked", "c"), ("removed", "c"),
    ("replace", "c"), ("recreate", "c"), ("deleted", None), ("unrelated", "b"),
])
def test_revalidate_after_slow_target_preparation(window, monkeypatch, change, expected):
    prepared, opened = [], []

    def prepare(binary, target, failure, **kwargs):
        prepared.append(target.name)
        if target.name != "b":
            return True
        state = RotationState(window)
        if change == "default":
            save_default(window, "d")
        elif change == "order":
            state.set_group("work", ["b", ".codex", "c", "d"])
        elif change == "blocked":
            state.mark_blocked("b", None)
        elif change == "removed":
            state.set_group("work", [".codex", "c", "d"])
        elif change == "replace":
            target.rename(target.with_name("retired"))
            target.mkdir()
        elif change == "recreate":
            # A filesystem may recycle the just-deleted directory's inode.
            (target / "sessions").unlink()
            target.rmdir()
            target.mkdir()
        elif change == "deleted":
            state.delete_group("work")
        else:
            state.set_group("other", ["d", "outside"])
        return True

    def session(binary, args, home, **kwargs):
        opened.append(home.name)
        if len(opened) == 1:
            return exhausted()
        kwargs["on_thread_opened"]()
        return 0, None

    monkeypatch.setattr(runner, "_prepare_resume", prepare)
    assert run(monkeypatch, session) == (0 if expected else runner.EXHAUSTED)
    assert prepared == (["b", expected] if expected not in ("b", None) else ["b"])
    assert opened == ([".codex", expected] if expected else [".codex"])


def test_unstable_preferences_stop_before_any_handoff(window, monkeypatch, capsys):
    prepared = []

    def prepare(binary, target, failure, **kwargs):
        prepared.append(target.name)
        assert len(prepared) <= 8
        save_default(window, "c" if target.name == "b" else "b")
        return True

    def session(binary, args, home, **kwargs):
        assert home.name == ".codex"
        return exhausted()

    monkeypatch.setattr(runner, "_prepare_resume", prepare)
    assert run(monkeypatch, session) == runner.RESUME_FAILED
    assert prepared[:2] == ["b", "c"]
    assert "频繁" in capsys.readouterr().err


def test_late_change_before_publication_keeps_original_source(window, monkeypatch):
    prepared = []
    callbacks = []

    def session(binary, args, home, **options):
        if home.name == ".codex":
            return exhausted()
        prepared.append(home.name)
        if home.name == "b":
            save_default(window, "c")
        options["before_handoff"]()
        assert options["trust_source"] == home_path(".codex")
        callbacks.append(home.name)
        options["on_thread_opened"]()
        return 0, None

    assert run(monkeypatch, session) == 0
    assert prepared == ["b", "c"]
    assert callbacks == ["c"]


def test_bridge_not_published_and_frontend_retained_on_late_change(window, monkeypatch):
    from contextlib import contextmanager
    from unittest.mock import Mock

    from codex_auto.rotation_window import RotationWindow

    @contextmanager
    def server(*args, **kwargs):
        save_default(window, "c")
        yield "fixture", Mock()

    win = RotationWindow()
    win.process = Mock()
    win.publish = Mock()
    win.release = Mock()
    monkeypatch.setattr(runner, "native_server", server)
    monkeypatch.setattr(runner, "deduplicate_installs", Mock())
    monkeypatch.setattr(runner, "ensure_local_daemon", Mock())
    monkeypatch.setattr(runner, "trust_cwd_enabled", lambda: False)
    home = home_path("b")
    with pytest.raises(runner._RouteChanged):
        runner._run_session(
            "/fixture", ["resume", THREAD], home, window=win, resume_goal=THREAD,
            before_handoff=lambda: runner._verify_route(
                RotationState(window), "work", ".codex", {".codex"}, "b", home.stat(),
            ),
        )
    win.publish.assert_not_called()
    win.release.assert_not_called()


@pytest.mark.parametrize(("default", "expected"), [
    ("d", "d"), (".codex", "c"), ("outside", "c"), (None, "c"),
])
def test_removed_source_starts_at_head_without_overwriting_outside_group(
    window, monkeypatch, default, expected,
):
    if default:
        save_default(window, default)
    calls = []

    def session(binary, args, home, **options):
        calls.append(home.name)
        if home.name == ".codex":
            RotationState(window).set_group("work", ["c", "b", "d"])
            return exhausted()
        options["on_thread_opened"]()
        return 0, None

    assert run(monkeypatch, session) == 0
    assert calls == [".codex", expected]
    assert cli.load_settings(window)[HOME_SETTING] == (default or expected)


def test_opened_target_removed_during_handoff_does_not_become_default(window, monkeypatch):
    save_default(window, ".codex")
    sync = []
    monkeypatch.setattr(runner.session_sync, "request", sync.append)

    def session(binary, args, home, **options):
        if home.name == ".codex":
            return exhausted()
        assert home.name == "b"
        RotationState(window).set_group("work", [".codex", "d"])
        options["on_thread_opened"]()
        return 0, None

    assert run(monkeypatch, session) == 0
    assert cli.load_settings(window)[HOME_SETTING] == ".codex"
    assert sync == [home_path("b")]


def test_recheck_respects_updated_membership_during_quota_probe(window, monkeypatch):
    state = RotationState(window)
    state.mark_blocked(".codex", None)
    state.mark_blocked("c", 1)
    state.mark_blocked("d", None)
    # b is unblocked but already rejected the original thread.
    probes = []

    def expired(binary, live, pending, *, first_available, group):
        assert group == "work"
        assert list(pending) == ["c"]
        assert first_available
        state.set_group("work", [".codex", "b", "c"])
        return set()

    def refresh(binary, live, members, *, group):
        probes.extend(members)
        return set()

    monkeypatch.setattr(runner, "recheck_expired", expired)
    monkeypatch.setattr(runner, "refresh_rotation_quota", refresh)
    runner._recheck_rotation_members("fixture", state, "work", ["c", "d", ".codex"])
    assert probes == [".codex"]


def test_new_member_and_new_preference_during_exhaustion_probe(window, monkeypatch):
    state = RotationState(window)
    calls = []

    def refresh(binary, live, members, *, group):
        assert set(members) == {"b", "c", "d"}
        state.clear_block("b")
        state.set_group("work", [".codex", "b", "outside"])
        save_default(window, "outside")
        return {"b"}

    def session(binary, args, home, **options):
        calls.append(home.name)
        if len(calls) == 1:
            for name in ("b", "c", "d"):
                state.mark_blocked(name, None)
            return exhausted()
        return 0, None

    monkeypatch.setattr(runner, "refresh_rotation_quota", refresh)
    assert run(monkeypatch, session) == 0
    assert calls == [".codex", "outside"]


def test_rejected_target_does_not_mask_exhausted_but_recoverable_peer(window, monkeypatch):
    calls = []

    def refresh(binary, live, members, *, group):
        assert "b" not in members
        live.clear_block("c")
        return {"c"}

    def session(binary, args, home, **options):
        calls.append(home.name)
        if len(calls) == 1:
            for name in ("c", "d"):
                RotationState(window).mark_blocked(name, None)
            return exhausted()
        if home.name == "b":
            raise runner.ResumeRejected(THREAD)
        return 0, None

    monkeypatch.setattr(runner, "refresh_rotation_quota", refresh)
    assert run(monkeypatch, session) == 0
    assert calls == [".codex", "b", "c"]


@pytest.mark.parametrize("expired", [False, True])
@pytest.mark.parametrize("delete_group", [False, True])
def test_queued_rechecks_observe_group_changes_before_starting_another_probe(
    window, monkeypatch, expired, delete_group,
):
    from codex_auto import quota, quota_recheck

    state = RotationState(window)
    for name in ("b", "c"):
        state.mark_blocked(name, 1 if expired else None)
    calls = []

    def probe(binary, directory, name, stop, **kwargs):
        calls.append(name)
        if name == "b":
            if delete_group:
                state.delete_group("work")
            else:
                state.set_group("work", [".codex", "b", "d"])
        return "不可用", "不可用", None, False

    monkeypatch.setattr(quota, "_MAX_PROBES", 1)
    monkeypatch.setattr(quota, "_refresh_home", probe)
    monkeypatch.setattr(quota_recheck, "_refresh_home", probe)
    runner._recheck_rotation_members("fixture", state, "work", ["b", "c"])
    assert calls == ["b"]
    assert state.quota_version("c")[1]


def test_disappearing_preferred_directory_does_not_abort_ordered_fallback(window, monkeypatch):
    from codex_auto import rotation

    def resolve(name):
        if name == "c":
            raise ValueError("directory removed after enumeration")
        return home_path(name)

    state = RotationState(window)
    monkeypatch.setattr(rotation, "home_path", resolve)
    target = state.next_home(state.members("work"), ".codex", set(), preferred="c")
    assert target == "b"


def test_absent_primary_directory_cannot_prevent_recheck_of_blocked_peer(window, monkeypatch):
    state = RotationState(window)
    state.mark_blocked("c", None)
    home_path(".codex").rename(window / "old")
    queries = []

    def refresh(binary, live, names, *, group):
        queries.extend(names)

    monkeypatch.setattr(runner, "refresh_rotation_quota", refresh)
    runner._recheck_rotation_members("fixture", state, "work", [".codex", "c"])
    assert queries == ["c"]
