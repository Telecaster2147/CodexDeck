import asyncio
import json
import threading
import time

from textual.app import App
from textual.widgets import Static

from codexdeck_management import tasks


def test_serialization_cancellation_and_redacted_retention(tmp_path, monkeypatch):
    monkeypatch.setattr(tasks, "AUTO_DIR", tmp_path)
    path = tmp_path / "deck-tasks.json"
    path.write_text(json.dumps({"events": [{"at": int(time.time()) - 259201}]}))

    class Fixture(App):
        def compose(self):
            yield Static("task", id="target")

    async def exercise():
        app = Fixture()
        async with app.run_test() as pilot:
            widget = app.query_one("#target")
            done, errors = [], []
            entered = threading.Event()

            def pending(task):
                task.progress("in progress")
                entered.set()
                task.stop.wait(5)
                task.checkpoint()

            async def until(condition):
                for _ in range(100):
                    if condition():
                        return
                    await pilot.pause(0.02)
                raise AssertionError("operation did not finish")

            assert tasks.submit(widget, "额度 private-name", pending, done.append,
                                cancellable=True, failed=errors.append)
            await until(entered.is_set)
            assert tasks.current(widget).message == "in progress"
            assert not tasks.submit(widget, "overlap", pending, done.append)
            tasks.current(widget).stop.set()
            await until(lambda: not tasks.busy(widget))
            assert not done and "已取消" in errors.pop()
            with tasks.task_lock():
                assert tasks.submit(widget, "busy", pending, done.append, failed=errors.append)
                await until(lambda: not tasks.busy(widget))
            assert "其他面板" in errors.pop()
            assert tasks.submit(widget, "Home private", lambda task: 42, done.append)
            await until(lambda: not tasks.busy(widget))
            assert done == [42]

    asyncio.run(exercise())
    assert "private" not in path.read_text()
    assert [event["result"] for event in json.loads(path.read_text())["events"]] == ["取消", "返回"]


def test_audit_keeps_at_most_500_recent_entries(tmp_path, monkeypatch):
    monkeypatch.setattr(tasks, "AUTO_DIR", tmp_path)
    path = tmp_path / "deck-tasks.json"
    now = int(time.time())
    path.write_text(json.dumps({"events": [{"at": now - i} for i in range(510, 0, -1)]}))
    task = type("AuditFixture", (), {"title": "删除 private", "started": time.monotonic()})
    tasks._audit(task, "ok")
    events = json.loads(path.read_text())["events"]
    assert len(events) == 500 and events[0]["at"] == now - 499
    assert events[-1]["kind"] == "删除" and "private" not in path.read_text()
