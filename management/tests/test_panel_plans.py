import asyncio
from dataclasses import replace

import pytest
from rich.text import Text
from test_panel import Harness, rendered, snapshot
from test_panel import auto_state as auto_state
from textual.widgets import DataTable

from codex_auto import quota
from codex_auto.storage import write_auto_config
from codexdeck_management.groups import GroupEditor
from codexdeck_management.panel_common import resolve_dialog_colors
from codexdeck_management.views.panel_query import RowProgress


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_plan_follows_home_across_widths_scopes_and_updates(auto_state, monkeypatch, lang):
    snapshot(auto_state, {"west": 10, "north": 20, "other": 30})
    cache = quota.load_snapshots(auto_state)
    cache["west"]["status"]["plan_type"] = "plus"
    cache["north"]["status"]["plan_type"] = "prolite"
    cache["other"]["status"]["plan_type"] = "private-future-tier"
    path = auto_state / "home-wake.json"
    write_auto_config(path, cache)
    original = path.read_bytes()
    monkeypatch.setattr(quota, "probe_connection", lambda *a, **k: pytest.fail("unexpected probe"))

    async def check():
        app = Harness(auto_state)
        app.language = lang
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            page = app.quota_page
            table = page.query_one(DataTable)
            assert str(table.get_cell("west", "plan")) == "Plus"
            assert str(table.get_cell(".codex", "plan")) == "—"
            assert "Plus" in rendered(page, "#quota-detail")
            assert "90%" in str(table.get_cell("west", "short"))
            assert "private" not in str(table.get_cell("other", "plan"))
            page.browse_group(None)
            assert "work" in str(table.get_cell("west", "groups"))
            assert str(table.get_cell("north", "plan")) == "Pro Lite"
            page.browse_group("work")
            for width in (100, 80, 60, 50, 140):
                await pilot.resize_terminal(width, 24)
                await pilot.pause()
                assert page._selected_name() == "west"
                assert "Plus" in rendered(page, "#quota-detail")
                assert table.max_scroll_x == 0
                if width == 50:
                    assert "plan" not in table.columns
                if width == 60:
                    assert "Plus" in str(table.get_cell("west", "name"))
            page._display_progress("west", RowProgress("查询失败"))
            assert "~Plus" in str(table.get_cell("west", "plan"))
            assert ("Stale" if lang == "en" else "旧值") in rendered(page, "#quota-detail")
            page._display_progress("west", RowProgress("可用"), replace(page._rows["west"], plan_type="pro"))
            assert str(table.get_cell("west", "plan")) == "Pro"
            assert "Pro" in rendered(page, "#quota-detail")
            app.default_screen.add_class("monochrome")
            page._update_row_cells(page._rows["west"])
            assert not table.get_cell("west", "plan").style

    asyncio.run(check())
    assert path.read_bytes() == original


def test_group_member_plan_distinguishes_unknown_from_unavailable(auto_state):
    snapshot(auto_state, {"west": 25})
    editor = GroupEditor("work", quota.RotationState(auto_state))
    editor._quota_rows["west"] = replace(
        editor._quota_rows["west"], short=None, week=None, stale=True, previous_week=None,
        short_applicable=False, week_applicable=None, plan_type="free",
    )
    for en in (False, True):
        hint = Text("west")
        editor._append_quota_hint(hint, "west", en=en, colors=resolve_dialog_colors(editor))
        assert "~Free" in hint.plain
        assert ("5h N/A · W —" if en else "5h 不适用 · 周 —") in hint.plain
