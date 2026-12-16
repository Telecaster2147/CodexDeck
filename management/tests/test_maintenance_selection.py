import asyncio

from test_maintenance import MaintenanceHarness, sandbox  # noqa: F401
from textual.widgets import Button, Checkbox, Select

from codexdeck_management import maintenance
from codexdeck_management.maintenance import MaintenancePage


def test_single_tool_and_explicit_combo_scope(monkeypatch, request):
    primary, other = request.getfixturevalue("sandbox")
    requests = []
    monkeypatch.setattr(
        maintenance, "present_plans", lambda _w, steps, *_a, **_kw: requests.append(steps)
    )

    async def check():
        app = MaintenanceHarness()
        async with app.run_test() as pilot:
            page = app.query_one(MaintenancePage)
            selector = page.query_one("#maintenance-home", Select)
            selector.set_options([("All", ""), ("Main", str(primary)), ("Peer", str(other))])
            single = page.query_one("#maintenance-single", Select)
            sync = page.query_one("#maintenance-step-sync", Checkbox)
            align = page.query_one("#maintenance-step-align", Checkbox)
            button = page.query_one("#maintenance-preview", Button)

            page.action_preview_combo()
            assert not requests
            sync.value = True
            align.value = True
            single.value = "sync"
            selector.value = str(primary)
            await pilot.pause()
            assert button.disabled and sync.disabled
            page.action_preview_single()
            assert not requests
            page.action_preview_combo()
            assert [step["op"] for step in requests.pop()] == ["align"]

            for home in (str(other), ""):
                selector.value = home
                await pilot.pause()
                assert not button.disabled and not sync.disabled
                page.action_preview_single()
                assert requests.pop() == [{"op": "sync", "home": home or None, "history": False}]
                page.action_preview_combo()
                assert [step["op"] for step in requests.pop()] == ["sync", "align"]

    asyncio.run(check())
