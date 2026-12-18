import asyncio
import threading
import time
from contextlib import nullcontext
from unittest.mock import Mock

import pytest
from test_panel import Harness, wait_for
from test_panel import auto_state as auto_state

from codex_auto import home_wake, quota
from codex_auto.rotation import RotationState
from codexdeck_management.homes import home_ref, verify_home
from codexdeck_management.panel_common import ChoiceDialog
from codexdeck_management.views import panel_single


@pytest.mark.parametrize("action", ["confirm", "replace", "cancel"])
def test_single_wake_holds_selected_target(auto_state, monkeypatch, action):
    calls = []
    monkeypatch.setattr(panel_single.cli, "resolve_real_codex", lambda _: "fixture")

    def wake(binary, directory, name, *, stop, verify_target, expected_identity, report):
        verify_target()
        calls.append(name)
        report("confirmed", None)

    monkeypatch.setattr(quota, "refresh_and_wake_home", wake)

    async def exercise():
        app = Harness(auto_state)
        async with app.run_test(size=(110, 28)) as pilot:
            await pilot.pause()
            page = app.quota_page
            assert page._view.group == "work"
            page._table.move_cursor(row=tuple(page._rows).index("other"))
            await pilot.press("w")
            assert isinstance(app.screen, ChoiceDialog)
            assert "other" in app.screen.explanation and "hi" in app.screen.explanation
            assert not calls
            page._table.move_cursor(row=tuple(page._rows).index("west"))
            if action == "replace":
                path = home_ref("other").path
                path.rename(path.with_name("old-other"))
                path.mkdir()
            if action == "cancel":
                await pilot.press("escape")
            else:
                await pilot.click("#quota-confirm-wake-one")
            await wait_for(pilot, lambda: app.deck_task is None)
            assert calls == (["other"] if action == "confirm" else [])
            if action == "replace":
                assert "Home 已变化" in page._receipt_state[0]
            if action == "confirm":
                assert page._progress["other"].expires_at is not None

    asyncio.run(exercise())


@pytest.mark.parametrize("clipboard_error", [False, True])
def test_copy_path_reports_success_or_write_error(auto_state, monkeypatch, clipboard_error):
    async def exercise():
        app = Harness(auto_state)
        copy = Mock(side_effect=OSError if clipboard_error else None)
        monkeypatch.setattr(app, "copy_to_clipboard", copy)
        async with app.run_test(size=(110, 28)) as pilot:
            await pilot.pause()
            page = app.quota_page
            page._table.move_cursor(row=tuple(page._rows).index("other"))
            panel_single.copy_path(page)
            copy.assert_called_once_with(str(home_ref("other").path))
            assert page._receipt_state[1] == ("warn" if clipboard_error else "ok")

    asyncio.run(exercise())


@pytest.mark.parametrize("outcome", ["confirmed", "lost", "identity", "replaced", "exhausted"])
def test_single_wake_reuses_locked_native_checks(auto_state, monkeypatch, outcome):
    now = int(time.time())
    target = home_ref("other")
    quota.persist_quota_batch(auto_state, "all", 4, 4)
    batch_file = auto_state / "quota-query.json"
    previous_batch = batch_file.read_bytes(), batch_file.stat().st_mtime_ns
    client = Mock()
    monkeypatch.setattr(quota, "WakeClient", lambda *a, **kw: client)
    monkeypatch.setattr(home_wake, "WakeClient", lambda *a, **kw: client)
    monkeypatch.setattr(home_wake, "log_note", lambda *a: None)
    monkeypatch.setattr(home_wake, "temporary_runtime", lambda *a: nullcontext(str(auto_state)))
    monkeypatch.setattr(home_wake, "codex_home_in_use", lambda *a, **kw: False)
    client.request.return_value = {"thread": {"ephemeral": True, "id": "fixture"}}

    def connect(binary, env, **kwargs):
        assert env["CODEX_HOME"] == str(target.path)
        with quota.quota_probe_lock(auto_state, wait=False) as acquired:
            assert not acquired
        return nullcontext(None)

    def observe(**kwargs):
        if outcome == "replaced" and client.snapshot.call_count == 3:
            target.path.rename(target.path.with_name("old-other"))
            target.path.mkdir()
        running = client.wake.called
        week = home_wake.Window(100 if outcome == "exhausted" else 5, now + 86400)
        short = home_wake.Window(1, now + 18000) if running else home_wake.Window(0, None)
        return "account", home_wake.Snapshot(short, week, False, False, True)

    def send(_thread, on_sent):
        on_sent()
        if outcome == "lost":
            raise quota.ProbeError("lost acknowledgement")

    monkeypatch.setattr(quota, "probe_connection", connect)
    monkeypatch.setattr(home_wake, "probe_connection", connect)
    client.snapshot.side_effect = observe
    client.wake.side_effect = send
    report = Mock()

    def run():
        quota.refresh_and_wake_home(
            "fixture", auto_state, "other", stop=threading.Event(), report=report,
            verify_target=lambda: verify_home(target),
            expected_identity="old" if outcome == "identity" else "account",
        )

    if outcome in {"identity", "lost", "replaced"}:
        with pytest.raises((quota.ProbeError, ValueError)):
            run()
    else:
        run()
    assert (batch_file.read_bytes(), batch_file.stat().st_mtime_ns) == previous_batch
    assert RotationState(auto_state).groups == {"work": ["west", "north"]}
    entry = quota.load_snapshots(auto_state).get("other", {})
    assert (entry.get("woken_at") is not None) == (outcome == "confirmed")
    assert (entry.get("pending") is not None) == (outcome == "lost")
    assert client.wake.call_count == int(outcome in {"confirmed", "lost"})
    if outcome == "confirmed":
        report.assert_called_with("confirmed", None)
        run()
        client.wake.assert_called_once()
        report.assert_called_with("skipped", "本轮已确认唤醒")
        assert quota.load_snapshots(auto_state)["other"]["woken_at"] == entry["woken_at"]
    if outcome == "exhausted":
        report.assert_called_with("skipped", "周额度已耗尽")
