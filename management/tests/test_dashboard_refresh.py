import asyncio
from unittest.mock import patch

from codexdeck.models import MonitorSnapshot
from codexdeck.preferences import CodexDeckPreferences
from codexdeck.presentation.tui import monitor_navigation
from test_dashboard import Engine, _setup_sandbox

from codexdeck_management import dashboard
from codexdeck_management.panel import QuotaPage


def test_page_switch_skips_hidden_navigation_and_refreshes_quota_once(tmp_path, monkeypatch):
    _setup_sandbox(tmp_path, monkeypatch)
    quota_refreshes = []
    original_refresh = QuotaPage.refresh_page

    def refresh(page):
        quota_refreshes.append(page)
        original_refresh(page)

    monkeypatch.setattr(QuotaPage, "refresh_page", refresh)

    async def check():
        app = dashboard.Dashboard(
            Engine(), MonitorSnapshot("", 2.0, []), sampling=False,
            preferences=CodexDeckPreferences(startup_animation=False),
        )
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            await pilot.press("f2")
            await pilot.pause()
            assert len(quota_refreshes) == 1
            with patch.object(monitor_navigation, "navigation_rows", wraps=monitor_navigation.navigation_rows) as rows:
                await app._clock_tick()
                app._apply_snapshot(MonitorSnapshot("next", 2.0, []))
                await pilot.pause()
                assert rows.call_count == 0
                await pilot.press("f1")
                assert rows.call_count >= 1
            await pilot.press("f2")
            assert len(quota_refreshes) == 2

    asyncio.run(check())
