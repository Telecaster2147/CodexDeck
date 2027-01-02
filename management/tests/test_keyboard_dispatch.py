"""Exercise Textual's actual dispatch without running a quota query or mutation."""

import asyncio

from codexdeck.preferences import CodexDeckPreferences
from codexdeck.presentation.tui.controls import APP_BINDINGS
from test_dashboard import Engine, MonitorSnapshot, _setup_sandbox, dashboard


def test_page_shortcut_dispatch(tmp_path, monkeypatch):
    _setup_sandbox(tmp_path, monkeypatch)

    async def exercise():
        app = dashboard.Dashboard(
            Engine(), MonitorSnapshot("", 2.0, []), sampling=False,
            preferences=CodexDeckPreferences(startup_animation=False),
        )
        async with app.run_test(size=(50, 20)) as pilot:
            missed = []
            for number in range(1, 5):
                if number > 1:
                    await pilot.press(f"f{number}")
                await pilot.pause(0.25)
                assert app.page == number
                owner = app if number == 1 else app.pages[number]
                bindings = APP_BINDINGS if number == 1 else owner.BINDINGS
                for binding in bindings:
                    key = binding.key
                    if number == 1 and key == "right_square_bracket":
                        continue  # In Dashboard the bracket goes to F2.
                    if number == 3 and key == "escape":
                        await pilot.press("slash")
                    if number == 4 and key == "escape":
                        await pilot.press("d")
                    name = "action_" + binding.action.partition("(")[0]
                    with monkeypatch.context() as patch:
                        calls = []

                        def invoked(*args):
                            calls.append(args)

                        patch.setattr(owner, name, invoked)
                        await pilot.press(key)
                        if len(calls) != 1:
                            missed.append((number, key, app.focused.id if app.focused else None))
                    if key == "escape" and number > 1:
                        await pilot.press("escape")
            assert not missed, missed

    asyncio.run(exercise())
