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
            sync = page.query_one("#maintenance-step-sync", Checkbox)
            align = page.query_one("#maintenance-step-align", Checkbox)
            sync_preview = page.query_one("#maint-preview-sync", Button)
            combine_btn = page.query_one("#maintenance-combine", Button)

            page.action_preview_combo()
            assert not requests
            sync.value = True
            align.value = True
            page._active_tool = "sync"
            selector.value = str(primary)
            await pilot.pause()
            assert sync_preview.disabled and sync.disabled
            assert not combine_btn.disabled and "(1)" in str(combine_btn.label)
            page.action_preview_single("sync")
            assert not requests
            page.action_preview_combo()
            assert [step["op"] for step in requests.pop()] == ["align"]

            for home in (str(other), ""):
                selector.value = home
                await pilot.pause()
                assert not sync_preview.disabled and not sync.disabled
                page.action_preview_single("sync")
                assert requests.pop() == [{"op": "sync", "home": home or None, "history": False}]
                page.action_preview_combo()
                assert [step["op"] for step in requests.pop()] == ["sync", "align"]

    asyncio.run(check())
