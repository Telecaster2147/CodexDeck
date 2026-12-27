"""F2 controls keep their scope and stay reachable when the terminal resizes."""

from __future__ import annotations

import asyncio

import pytest
from rich.cells import cell_len
from textual.app import App, ComposeResult
from textual.containers import VerticalScroll
from textual.widgets import Button, Static

from codex_auto.homes import HOME_SETTING
from codex_auto.rotation import RotationState
from codexdeck_management.panel import QuotaPage
from codexdeck_management.panel_data import OVERRIDES


class LayoutHarness(App):
    CSS_PATH = QuotaPage.CSS_PATH
    CSS = ".chrome { height: 1; }"

    def __init__(self, page: QuotaPage, language: str) -> None:
        super().__init__()
        self.page = page
        self.language = language

    def compose(self) -> ComposeResult:
        yield Static("F1 F2 F3 F4", classes="chrome")
        yield self.page
        yield Static("Keyboard shortcuts", classes="chrome")


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_quota_layout_keeps_actions_and_receipt_visible(tmp_path, monkeypatch, lang):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("NO_COLOR", "1")
    for key in (*OVERRIDES, HOME_SETTING):
        monkeypatch.delenv(key, raising=False)
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".multicodex" / "other").mkdir(parents=True)
    directory = tmp_path / "auto"
    state = RotationState(directory)
    state.set_group("work", [".codex"])
    state.select("work")
    page = QuotaPage(directory)

    async def run():
        app = LayoutHarness(page, lang)
        async with app.run_test(size=(50, 20)) as pilot:
            for width in (50, 60, 80, 100, 120):
                for height in (20, 24, 30):
                    await pilot.resize_terminal(width, height)
                    await pilot.pause()
                    table = page.query_one("#quota-table")
                    detail = page.query_one("#quota-detail-scroll", VerticalScroll)
                    receipt = page.query_one("#quota-receipt")
                    assert table.region.height >= 3
                    assert detail.region.height >= 3
                    assert receipt.region.bottom <= height - 1
                    if width >= 100:
                        assert table.region.right < detail.region.x
                    else:
                        assert table.region.bottom < detail.region.y

                    for button in page.query("#quota-global-bar Button"):
                        assert button.region.height == 1, button.id
                        assert button.region.right <= width, button.id
                        assert cell_len(str(button.label)) <= button.content_size.width, (
                            width, height, button.id, str(button.label)
                        )
                    for panel_id in ("quota-list-panel", "quota-detail-panel"):
                        panel = page.query_one(f"#{panel_id}")
                        for button in panel.query(Button).exclude(".quota-membership-tag"):
                            if button.display:
                                assert button.region.height == 1, button.id
                                assert button.region in panel.region, button.id
                                assert cell_len(str(button.label)) <= button.content_size.width, (
                                    width, height, button.id, str(button.label)
                                )
                    assert not page.query("#quota-guide")
                    if width >= 80 and height >= 24:
                        assert page.query_one("#quota-detail-title").display
                    assert page.query_one("#quota-delete").region.bottom == receipt.region.y - (
                        1 if width >= 100 or height >= 24 else 0
                    )

    asyncio.run(run())
