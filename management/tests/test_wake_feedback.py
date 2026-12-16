import asyncio

import pytest
from test_panel import Harness, snapshot
from test_panel import auto_state as auto_state
from textual.widgets import DataTable

from codex_auto import quota
from codexdeck_management import panel


@pytest.mark.parametrize("running", [True, False])
def test_wake_feedback_expires_per_home_without_a_probe(auto_state, monkeypatch, running):
    snapshot(auto_state, {"west": 20, "north": 40})
    clock = [1000.0]
    monkeypatch.setattr(panel, "monotonic", lambda: clock[0])
    monkeypatch.setattr(quota, "refresh_quota", lambda *a, **kw: pytest.fail("unexpected probe"))

    async def exercise():
        app = Harness(auto_state)
        async with app.run_test(size=(110, 28)) as pilot:
            await pilot.pause()
            page = app.quota_page
            table = page.query_one(DataTable)
            page._query_running = running
            page._display_progress("west", panel.RowProgress("唤醒确认"))
            clock[0] += 119
            page._display_progress("north", panel.RowProgress("唤醒确认"))
            page._poll_local()
            assert str(table.get_row_at(0)[1]) == "唤醒确认"
            clock[0] += 1
            page._poll_local()
            assert str(table.get_row_at(0)[1]) == "可用"
            assert "west" not in page._progress
            assert str(table.get_row_at(1)[1]) == "唤醒确认"
            page._display_progress("west", panel.RowProgress("已发待核"))
            clock[0] += 120
            page._poll_local()
            assert str(table.get_row_at(1)[1]) == "可用"
            assert page._progress["west"].label == "已发待核"

    asyncio.run(exercise())
