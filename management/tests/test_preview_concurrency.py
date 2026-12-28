import asyncio
import fcntl
import threading
from types import SimpleNamespace

import pytest
from test_library import LibraryHarness
from test_maintenance import MaintenanceHarness
from test_maintenance import sandbox as sandbox
from test_panel import wait_for
from textual.widgets import Button, Checkbox

from codexdeck_management import maintenance_backend as backend
from codexdeck_management import sessions, tasks
from codexdeck_management.library import LibraryPage
from codexdeck_management.maintenance import MaintenancePage, PlanScreen
from codexdeck_management.session import guards as sessions_guards


def test_subprocess_read_preview_bypasses_only_quota_contention(sandbox):
    lockfile = sessions_guards.quota_lock_path()
    lockfile.parent.mkdir()
    steps = [{"op": "prune-archived", "home": str(sandbox[0])}]
    with lockfile.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        plans = backend.request("preview", steps, allow_quota=True)
        assert plans[0]["details"]
        assert not plans[0]["issues"], plans
        assert "正在查询" in backend.request("preview", steps)[0]["issues"][0]
        with pytest.raises(RuntimeError, match="正在查询"):
            backend.request("execute", plans)
        with sessions.session_changes():
            blocked = backend.request("preview", steps, allow_quota=True)
        assert "写入操作正在运行" in blocked[0]["issues"][0]
        assert "正在查询" in backend.request("preview", [{"op": "prune-history"}])[0]["issues"][0]
        assert not backend.request("preview", [{"op": "history-stats"}], allow_quota=True)[0]["issues"]
        with pytest.raises(RuntimeError, match="不能与额度查询并行"):
            backend.request("preview", [{"op": "align"}], allow_quota=True)
    assert list((sandbox[0] / "archived_sessions").glob("*.jsonl"))
    assert backend.last_run() is None


def test_maintenance_scan_and_single_preview_during_quota_cannot_apply(sandbox, monkeypatch):
    calls = []
    release_quota = threading.Event()

    def request(mode, steps, *, allow_quota=False, **_):
        calls.append((mode, steps[0]["op"], allow_quota))
        return [{"step": steps[0], "scope": [], "issues": [], "token": "approved",
                 "details": {"blockers": [], "targets": [
                     {"pid": 1, "ppid": 0, "client": "codex", "home": str(sandbox[0]), "reason": "fixture"}
                 ]}}]

    monkeypatch.setattr(backend, "request", request)

    async def check():
        app = MaintenanceHarness()
        async with app.run_test(size=(100, 28)) as pilot:
            owner = SimpleNamespace(app=app)
            assert tasks.submit(owner, "quota", lambda _: release_quota.wait(10),
                                lambda _: None, lane="quota")
            try:
                page = app.query_one(MaintenancePage)
                page.action_rescan()
                await wait_for(pilot, lambda: page._known == list(sandbox) and tasks.current(page) is None)
                assert tasks.current(owner) is not None

                page.query_one("#maintenance-step-clean", Checkbox).value = True
                page.action_preview_combo()
                page.action_preview_single("align")
                await pilot.pause()
                assert not calls

                page.action_preview_single("clean")
                await wait_for(pilot, lambda: isinstance(app.screen, PlanScreen) and app.screen.is_mounted)
                first = app.screen
                button = app.screen.query_one("#plan-apply", Button)
                assert button.disabled
                assert "重新预览" in app.screen.plans[0]["issues"][-1]
                button.press()
                await pilot.pause()
                assert calls == [("preview", "clean", True)]
                release_quota.set()
                await wait_for(pilot, lambda: tasks.current(owner) is None)
                await pilot.click("#plan-retry")
                await wait_for(pilot, lambda: app.screen is not first
                               and isinstance(app.screen, PlanScreen) and app.screen.is_mounted)
                assert not app.screen.query_one("#plan-apply", Button).disabled
                assert calls == [("preview", "clean", True)] * 2
            finally:
                release_quota.set()
                await pilot.pause(.10)

    asyncio.run(check())


def test_library_initial_scan_during_quota(sandbox):
    release_quota = threading.Event()

    async def check():
        app = LibraryHarness()
        async with app.run_test(size=(100, 28)) as pilot:
            owner = SimpleNamespace(app=app)
            assert tasks.submit(owner, "quota", lambda _: release_quota.wait(10),
                                lambda _: None, lane="quota")
            try:
                page = app.query_one(LibraryPage)
                page.refresh_page()
                await wait_for(pilot, lambda: page._library is not None)
                assert page._library.homes == list(sandbox)
                assert tasks.current(owner) is not None
            finally:
                release_quota.set()
                await pilot.pause(.10)

    asyncio.run(check())
