from __future__ import annotations

import asyncio

import pytest
from textual.app import App
from textual.widgets import Button, DataTable, OptionList

from codex_auto.rotation import RotationState
from codexdeck_management.panel import QuotaPage
from codexdeck_management.panel_common import ChoiceDialog
from codexdeck_management.views.panel_membership import Memberships


@pytest.fixture
def groups(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CODEX_AUTO_HOME_GROUP", raising=False)
    monkeypatch.delenv("CODEX_AUTO_DIR", raising=False)
    (tmp_path / ".codex").mkdir()
    for name in ("north", "west"):
        (tmp_path / ".multicodex" / name).mkdir(parents=True)
    directory = tmp_path / "auto"
    state = RotationState(directory)
    state.set_group("active", ["north", "west"])
    state.set_group("solo", ["west"], auto_join=True)
    state.select("active")
    return directory


def test_membership_tags_browse_and_picker_appends(groups):
    class Harness(App):
        CSS_PATH = QuotaPage.CSS_PATH
        language = "en"
        deck_active_homes = set()

        def compose(self):
            yield QuotaPage(groups)

    async def run():
        app = Harness()
        async with app.run_test(size=(120, 26)) as pilot:
            await pilot.pause()
            page = app.query_one(QuotaPage)
            table = page.query_one(DataTable)
            strip = page.query_one(Memberships)
            table.move_cursor(row=table.get_row_index("west"))
            await pilot.pause()
            tags = list(strip.query(Button))
            assert [(tag.name, str(tag.label)) for tag in tags] == [
                ("active", "★ active 2/2"), ("solo", "solo 1/1"),
            ]
            tags[1].press()
            await pilot.pause()
            assert page._view.group == "solo"
            assert RotationState(groups).selected == "active"
            page.query_one("#quota-membership", Button).press()
            await pilot.pause()
            assert isinstance(app.screen, ChoiceDialog)
            assert "The group will be deleted." in app.screen.explanation
            await pilot.press("escape")
            assert RotationState(groups).groups["solo"] == ["west"]
            table.move_cursor(row=table.get_row_index("north"))
            await pilot.pause()
            join_btn = strip.query_one("#quota-join-other", Button)
            assert str(join_btn.label) == "+ Join"
            join_btn.press()
            await pilot.pause()
            assert app.screen.query_one(OptionList).option_count == 1
            await pilot.press("enter")
            for _ in range(30):
                if RotationState(groups).groups["solo"] == ["west", "north"]:
                    break
                await pilot.pause(0.02)
            assert RotationState(groups).groups["solo"] == ["west", "north"]

    asyncio.run(run())
