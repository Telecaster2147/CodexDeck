import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from textual.app import App
from textual.widgets import Static

from codexdeck_management import tasks


def test_cross_window_limits_and_old_exclusive_lock(tmp_path, monkeypatch):
    monkeypatch.setattr(tasks, "AUTO_DIR", tmp_path)
    with tasks.task_lock("quota"), tasks.task_lock("config"), tasks.task_lock("read"):
        with tasks.task_lock("read"):
            for lane in ("exclusive", "config", "quota", "read"):
                with pytest.raises(RuntimeError, match="其他面板"), tasks.task_lock(lane):
                    pytest.fail("unexpected concurrent task")
    with tasks.task_lock():
        for lane in ("quota", "config", "read"):
            with pytest.raises(RuntimeError, match="其他面板"), tasks.task_lock(lane):
                pytest.fail("legacy exclusive lock must win")
    with pytest.raises(ValueError), tasks.task_lock("typo"):
        pytest.fail("never guess the lock type")


def test_audit_parallel_completion_keeps_every_record(tmp_path, monkeypatch):
    monkeypatch.setattr(tasks, "AUTO_DIR", tmp_path)
    item = SimpleNamespace(title="额度 secret", started=0)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda _: tasks._audit(item, "返回"), range(32)))
    payload = (tmp_path / "deck-tasks.json").read_text()
    assert len(json.loads(payload)["events"]) == 32
    assert "secret" not in payload


def test_independent_progress_and_callbacks(tmp_path, monkeypatch):
    monkeypatch.setattr(tasks, "AUTO_DIR", tmp_path)

    class Fixture(App):
        def compose(self):
            for name in ("quota", "library", "maintenance"):
                yield Static(name, id=name)

    async def exercise():
        app = Fixture()
        async with app.run_test() as pilot:
            q, lib, maint = [app.query_one(f"#{k}") for k in ("quota", "library", "maintenance")]
            results = []
            started = threading.Barrier(5)
            release = threading.Event()

            def work(task):
                started.wait(timeout=5)
                release.wait(timeout=5)
                return task.title

            try:
                for page, lane in ((q, "config"), (q, "quota"), (lib, "read"), (maint, "read")):
                    assert tasks.submit(page, page.id + lane, work, results.append, lane=lane)
                await asyncio.to_thread(started.wait, 5)
                assert len(tasks.running(app)) == 4
                assert tasks.current(q) is app.deck_task
                assert tasks.current(q).lane == "quota"
                assert tasks.current(lib) is not tasks.current(maint)
                assert not tasks.submit(lib, "duplicate", work, results.append, lane="read")
                assert not tasks.submit(maint, "write", work, results.append)
                assert not tasks.submit(q, "second", work, results.append, lane="quota")
            finally:
                release.set()
            for _ in range(50):
                if not tasks.running(app):
                    break
                await pilot.pause(.02)
            assert sorted(results) == ["libraryread", "maintenanceread", "quotaconfig", "quotaquota"]
            assert app.deck_task is None
            app._quit_when_ready = True
            assert not tasks.submit(lib, "late", work, results.append, lane="read")

    asyncio.run(exercise())
