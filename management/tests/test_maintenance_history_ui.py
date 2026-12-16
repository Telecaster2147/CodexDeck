import asyncio

from test_maintenance import MaintenanceHarness
from test_sessions import MAIN
from textual.widgets import Button, Input, Select

from codexdeck_management import maintenance
from codexdeck_management.maintenance import MaintenancePage, PlanScreen


def test_history_tools_require_explicit_restore_scope(monkeypatch):
    requests = []
    monkeypatch.setattr(
        maintenance, "present_plans", lambda _w, steps, *_a, **_kw: requests.extend(steps)
    )

    async def check():
        app = MaintenanceHarness()
        async with app.run_test(size=(50, 20)) as pilot:
            page = app.query_one(MaintenancePage)
            home = page.query_one("#maintenance-home", Select)
            home.set_options([("All", ""), ("Fixture", "/fixture/home")])
            tool = page.query_one("#maintenance-single", Select)
            thread = page.query_one("#maintenance-history-thread", Input)
            assert not thread.display
            for operation in ("history-stats", "prune-history", "recover"):
                tool.value = operation
                page.action_preview_single()
                assert requests.pop() == {"op": operation, "home": None}

            tool.value = "restore-history"
            await pilot.pause()
            assert thread.display and thread.region.width > 0
            thread.value = MAIN
            page.action_preview_single()
            assert not requests
            home.value = "/fixture/home"
            thread.value = "invalid"
            page.action_preview_single()
            assert not requests
            thread.value = MAIN
            page.action_preview_single()
            assert requests.pop() == {"op": "restore-history", "home": "/fixture/home", "thread": MAIN}

    asyncio.run(check())


def test_history_statistics_and_empty_results_are_readonly():
    async def check():
        app = MaintenanceHarness()
        async with app.run_test() as pilot:
            for operation, details in (
                ("history-stats", {"homes": [], "threads": [], "item_bytes": 0}),
                ("prune-history", {"targets": [], "item_bytes": 0}),
                ("recover", {"targets": []}),
            ):
                plan = {"step": {"op": operation}, "issues": [], "scope": [], "details": details}
                screen = PlanScreen([plan], "", lang="en")
                app.push_screen(screen)
                await pilot.pause()
                assert screen.query_one("#plan-apply", Button).disabled
                if operation == "recover":
                    detail = str(screen.query_one(".plan-step-detail").content)
                    assert "No interrupted deletion records in this scope." in detail
                    assert not screen.query("#plan-protected")
                await pilot.press("escape")

    asyncio.run(check())
