import asyncio
import threading
import time
from contextlib import nullcontext
from unittest.mock import Mock

import pytest
from test_panel import Harness, rendered, snapshot, wait_for
from test_panel import auto_state as auto_state
from textual.widgets import Button, DataTable

from codex_auto import cli, quota
from codex_auto.home_wake import Snapshot, Window


@pytest.mark.parametrize("size,index", [((50, 20), 3), ((120, 30), 1)])
def test_detail_refresh_only_probes_original_selection(auto_state, monkeypatch, size, index):
    snapshot(auto_state, {"west": 25, "north": 60, "other": 45})
    quota.persist_quota_batch(auto_state, "all", 3, 4)
    batch = auto_state / "quota-query.json"
    before = batch.read_bytes()
    saved = quota.load_snapshots(auto_state)
    selected = ("west", "north", ".codex", "other")[index]
    entered, release = threading.Event(), threading.Event()
    calls = []

    def connect(binary, env, **kwargs):
        calls.append(env["CODEX_HOME"])
        return nullcontext(None)

    def read(**kwargs):
        entered.set()
        assert release.wait(4)
        return "fixture", Snapshot(Window(0, None), Window(24, int(time.time()) + 86400),
                                   False, False, True, plan_type="plus")

    monkeypatch.setattr(cli, "resolve_real_codex", lambda *_: "/fixture")
    monkeypatch.setattr(quota, "probe_connection", connect)
    client = Mock()
    client.snapshot.side_effect = read
    monkeypatch.setattr(quota, "WakeClient", lambda *a, **kw: client)
    wake = Mock(side_effect=AssertionError("must never wake"))
    monkeypatch.setattr(quota, "wake_quota", wake)
    monkeypatch.setattr(quota, "schedule_wake", wake)

    async def run():
        app = Harness(auto_state)
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            page = app.quota_page
            table = page.query_one(DataTable)
            assert page._view.group == "work"
            table.move_cursor(row=index, animate=False)
            await pilot.pause()
            button = page.query_one("#quota-refresh-one", Button)
            assert button.region.y < size[1] and button.region.right <= size[0]
            try:
                assert await pilot.click(button)
                await wait_for(pilot, entered.is_set)
                assert button.disabled and page.query_one("#quota-wake", Button).disabled
                table.move_cursor(row=0, animate=False)
            finally:
                release.set()
            await wait_for(pilot, lambda: app.deck_task is None)
            assert not button.disabled and page._selected_name() == "west"
            assert f"{selected} · 额度已刷新" in rendered(page, "#quota-receipt")
            assert "76%" in str(table.get_cell(selected, "week"))
            assert page._rows[selected].plan_type == "plus"
            if size[0] >= 120:
                assert str(table.get_cell(selected, "plan")) == "Plus"

    asyncio.run(run())
    assert len(calls) == 1 and calls[0].endswith("/" + selected)
    wake.assert_not_called()
    client.wake.assert_not_called()
    client.request.assert_not_called()
    after = quota.load_snapshots(auto_state)
    assert after.pop(selected)["outcome"] == "ready"
    saved.pop(selected)
    assert after == saved and batch.read_bytes() == before


@pytest.mark.parametrize("reason", ["查询超时", "查询已中断，沿用当前标记"])
def test_single_failure_or_stop_keeps_previous_reading(auto_state, monkeypatch, reason):
    snapshot(auto_state, {"west": 20})
    saved = quota.load_snapshots(auto_state)
    saved["west"]["status"]["plan_type"] = "pro"
    quota.write_auto_config(auto_state / "home-wake.json", saved)
    monkeypatch.setattr(cli, "resolve_real_codex", lambda *_: "fixture")
    monkeypatch.setattr(quota, "_refresh_home",
                        lambda *a, **kw: quota.QuotaRefresh("可用", "可用", reason, False))

    async def run():
        app = Harness(auto_state)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            assert await pilot.click("#quota-refresh-one")
            await wait_for(pilot, lambda: app.deck_task is None)
            if reason == "查询超时":
                assert "west · 查询超时" in rendered(app.quota_page, "#quota-receipt")
                assert "~Pro" in rendered(app.quota_page, "#quota-detail")
            else:
                assert app.quota_page._receipt_state == ("west · 查询已停止", "")
                table = app.quota_page.query_one(DataTable)
                assert table.get_cell("west", "status").style == "dim"
                assert str(table.get_cell("west", "plan")) == "Pro"
            assert quota.load_snapshots(auto_state) == saved
            assert not (auto_state / "quota-query.json").exists()

    asyncio.run(run())
