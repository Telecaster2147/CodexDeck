import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from codexdeck.models import (
    MonitorSnapshot,
    ProcessIdentity,
)
from textual.widgets import Button, Input, Static, Tabs

from codex_auto import cli, constants, quota, quota_view
from codexdeck_management import dashboard, panel_data, tasks
from codexdeck_management.i18n import BRAILLE_SPINNER
from codexdeck_management.maintenance import MaintenancePage


class Engine:
    interval = 2.0

    def pin_session(self, session):
        pass


def _setup_sandbox(tmp_path, monkeypatch):
    from codexdeck_management import panel

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / ".codex"))
    monkeypatch.setenv("CODEX_AUTO_DIR", str(tmp_path / "state"))
    (tmp_path / ".codex").mkdir(exist_ok=True)
    for module in (constants, cli, quota_view, tasks, quota, panel, panel_data):
        monkeypatch.setattr(module, "AUTO_DIR", tmp_path / "state", raising=False)
    monkeypatch.setattr(quota, "refresh_quota", lambda *a, **kw: pytest.fail("unexpected probe"))


@pytest.mark.parametrize("width,height", [(120, 30), (80, 24), (50, 20)])
def test_four_pages_preserve_navigation_and_do_not_start_codex(width, height, tmp_path, monkeypatch):
    _setup_sandbox(tmp_path, monkeypatch)

    async def exercise():
        app = dashboard.Dashboard(Engine(), MonitorSnapshot("", 2.0, []), sampling=False)
        async with app.run_test(size=(width, height)) as pilot:
            await pilot.pause()
            assert app.page == 1
            assert str(app.query_one("#deck-f2", Button).label) == (
                "F2 轮换" if width < 72 else "F2 Home 与轮换"
            )
            assert app.query_one("#deck-f4").region.right <= width
            assert app.query_one("#deck-count").content_size.width > 0
            assert app.query_one("#deck-nav").region.height == 1
            assert app.query_one("#deck-summary").region.height == 0
            assert app.query_one("#shortcut-footer").region.height == 1
            assert app.query_one("#shortcut-footer").region.y == height - 1
            await pilot.press("f2")
            await pilot.pause()
            assert app.page == 2 and app.query_one("#quota-tabs").display
            assert app.query_one("#deck-quota").region.height > 0
            assert app.query_one("#workspace").region.height == 0
            assert app.query_one("#deck-summary").region.height == 0
            assert app.query_one("#shortcut-footer").region.height == 1
            assert app.query_one("#shortcut-footer").region.y == height - 1
            await pilot.press("ctrl+g")
            await pilot.pause(0.25)
            assert app.page == 3
            assert app.query_one("#deck-library").region.height > 0
            assert app.query_one("#shortcut-footer").region.height == 1
            assert app.query_one("#shortcut-footer").region.y == height - 1
            await pilot.click("#deck-f4")
            await pilot.pause(0.25)
            assert app.page == 4
            assert app.query_one("#deck-maintenance").region.height > 0
            assert app.query_one("#shortcut-footer").region.height == 1
            assert app.query_one("#shortcut-footer").region.y == height - 1
            await pilot.press("f1", "1", "2")
            await pilot.pause()
            assert app.page == 1 and app.query_one("#detail-tabs", Tabs).active == "terminal-tab"
            assert app.query_one("#deck-zone").region.height == 0
            assert app.query_one("#deck-summary").region.height == 0
            await pilot.press("q")
        assert not list(Path(tmp_path / ".codex").iterdir())

    asyncio.run(exercise())


def test_alt_keys_and_bracket_page_switching_respect_input_focus(tmp_path, monkeypatch):
    _setup_sandbox(tmp_path, monkeypatch)

    async def exercise():
        app = dashboard.Dashboard(Engine(), MonitorSnapshot("", 2.0, []), sampling=False)
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            await pilot.press("alt+3")
            await pilot.pause(0.2)
            assert app.page == 3

            # Typing [ or ] inside an Input must NOT switch pages.
            ws_input = app.query_one("#library-workspace", Input)
            ws_input.focus()
            await pilot.pause()
            await pilot.press("left_square_bracket", "right_square_bracket")
            await pilot.pause()
            assert app.page == 3
            assert ws_input.value == "[]"

            # Moving focus off the Input restores [ / ] page switching.
            app.query_one("#deck-f3", Button).focus()
            await pilot.pause()
            await pilot.press("right_square_bracket")
            await pilot.pause(0.2)
            assert app.page == 4
            await pilot.press("left_square_bracket")
            await pilot.pause(0.2)
            assert app.page == 3
            await pilot.press("alt+2")
            await pilot.pause(0.2)
            assert app.page == 2
            await pilot.press("alt+1")
            await pilot.pause()
            assert app.page == 1

    asyncio.run(exercise())


def test_navigation_row_context_omits_question_mark_for_unmanaged(tmp_path, monkeypatch):
    _setup_sandbox(tmp_path, monkeypatch)
    p_managed = SimpleNamespace(pid=101, identity=ProcessIdentity(pid=101, start_time=1000))
    p_native = SimpleNamespace(pid=202, identity=ProcessIdentity(pid=202, start_time=2000))
    s_managed = SimpleNamespace(key="k-managed", instance_id="i1", process=p_managed, process_exited=False)
    s_native = SimpleNamespace(key="k-native", instance_id="i2", process=p_native, process_exited=False)
    snapshot = MonitorSnapshot(
        "",
        2.0,
        [
            SimpleNamespace(
                instance_id="i1",
                paths=SimpleNamespace(codex_home=Path("/tmp/work-a")),
                sessions=[s_managed],
            ),
            SimpleNamespace(
                instance_id="i2",
                paths=SimpleNamespace(codex_home=Path("/tmp/work-b")),
                sessions=[s_native],
            ),
        ],
    )
    monkeypatch.setattr(dashboard, "_managed", lambda proc: "Auto" if proc.pid == 101 else "")
    app = dashboard.Dashboard(Engine(), snapshot, sampling=False)
    app._read_contexts()
    assert app.navigation_row_context(s_managed) == "work-a · Auto"
    assert app.navigation_row_context(s_native) == "work-b"


def test_running_task_displays_spinner_and_elapsed_in_top_capsule(tmp_path, monkeypatch):
    _setup_sandbox(tmp_path, monkeypatch)

    async def exercise():
        app = dashboard.Dashboard(Engine(), MonitorSnapshot("", 2.0, []), sampling=False)
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            assert app.query_one("#deck-summary").region.height == 0

            class DummyTask:
                title = "预览维护"
                cancellable = True
                started = 0.0
                message = "正在扫描 Home"

            app.deck_task = DummyTask()
            app._show_progress()
            await pilot.pause()
            capsule = str(app.query_one("#deck-count", Static).content)
            assert any(frame in capsule for frame in BRAILLE_SPINNER)
            assert "预览维护" in capsule
            assert "Ctrl+K" in capsule
            assert app.query_one("#deck-summary").region.height == 1
            assert "正在扫描 Home" in str(app.query_one("#deck-summary", Static).content)

            app.deck_task = None
            app._show_progress()
            await pilot.pause()
            assert app.query_one("#deck-summary").region.height == 0

    asyncio.run(exercise())


def test_bilingual_switching_palette_and_help_modal(tmp_path, monkeypatch):
    _setup_sandbox(tmp_path, monkeypatch)

    async def exercise():
        app = dashboard.Dashboard(Engine(), MonitorSnapshot("", 2.0, []), sampling=False)
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            await pilot.press("f4")
            await pilot.pause(0.2)
            assert app.page == 4

            # Switch language dynamically
            app.language = "en"
            app._on_language_changed()
            await pilot.pause()
            assert str(app.query_one("#deck-f2", Button).label) == "F2 Homes & Rotation"
            assert str(app.query_one("#deck-f4", Button).label) == "F4 Maintenance"
            assert str(app.query_one("#maintenance-scope-title", Static).content) == "Scope"

            cmds = app.deck_palette_commands()
            titles = [title for title, _, _ in cmds]
            assert any("Maintenance" in title for title in titles)
            assert any("Rescan Scope" in title for title in titles)

            # Help modal opens and closes cleanly on F4
            await pilot.press("question_mark")
            await pilot.pause()
            assert len(app.screen_stack) > 1
            await pilot.press("escape")
            await pilot.pause()
            assert len(app.screen_stack) == 1
            assert isinstance(app.query_one("#deck-maintenance"), MaintenancePage)

            # F3 help entries mention narrow-screen 'o' toggle consistently in both languages
            for lang_code in ("zh", "en"):
                f3_rows = dict(dict(dashboard.HELP_SECTIONS[lang_code])[
                    "F3 · 会话库" if lang_code == "zh" else "F3 · Session Library"
                ])
                assert ("各 Home 同步状态" if lang_code == "zh" else "Per-Home Sync Status") in f3_rows
                assert any("o" in keys and ("选项" in desc or "options" in desc) for keys, desc in f3_rows.items())

            await pilot.press("f3")
            await pilot.pause(0.2)
            assert app.page == 3
            await pilot.press("question_mark")
            await pilot.pause()
            assert len(app.screen_stack) > 1
            await pilot.press("escape")
            await pilot.pause()
            assert len(app.screen_stack) == 1

    asyncio.run(exercise())


def test_active_homes_require_a_live_session(tmp_path):
    def instance(name, *exited):
        return SimpleNamespace(
            paths=SimpleNamespace(codex_home=tmp_path / name),
            sessions=[SimpleNamespace(process_exited=value) for value in exited],
        )

    snapshot = SimpleNamespace(instances=[
        instance("first", True, False, False), instance("second", False),
        instance("exited", True), instance("empty"),
    ])
    assert dashboard.Dashboard.deck_active_homes.fget(SimpleNamespace(snapshot=snapshot)) == {
        tmp_path / "first", tmp_path / "second",
    }


def test_busy_warning_survives_screen_composition_and_live_progress(tmp_path, monkeypatch):
    from codexdeck_management.panel import QuotaPage

    _setup_sandbox(tmp_path, monkeypatch)

    async def exercise():
        app = dashboard.Dashboard(Engine(), MonitorSnapshot("", 2.0, []), sampling=False)
        async with app.run_test(size=(120, 30), notifications=True) as pilot:
            await pilot.press("f2")
            await pilot.pause()
            page = app.query_one(QuotaPage)
            task = tasks.Task(page, "测试", True)
            app.deck_task = task
            summary = app.query_one("#deck-summary", Static)

            def visible():
                # Widget content alone did not expose broken glyphs in the overlay.
                return app.screen._compositor.render_strips()[summary.region.y].text

            for width in (120, 105, 80, 60, 50):
                await pilot.resize_terminal(width, 30 if width >= 100 else 20)
                assert not tasks.submit(page, "overlap", lambda _: pytest.fail(), lambda _: None)
                task.progress("进度更新")
                app._show_progress()
                await pilot.pause()
                assert "已有管理任务正在进行" in visible()
                assert "进度更新" in visible()
                assert not app.screen.query("Toast")

            task.notice_until = 0
            app._show_progress()
            await pilot.pause()
            assert "已有管理任务" not in visible()
            assert "进度更新" in visible()
            app.language = "en"
            page._start_query(False)
            await pilot.pause()
            assert "Management task already running" in visible()
            app.deck_task = None
            app._show_progress()
            await pilot.pause()
            assert summary.region.height == 0

    asyncio.run(exercise())


@pytest.mark.parametrize(("quit_choice", "language"), [("wait", "zh"), ("stop", "en")])
def test_parallel_tasks_show_progress_cancel_by_page_and_drain_on_quit(
    quit_choice, language, tmp_path, monkeypatch,
):
    _setup_sandbox(tmp_path, monkeypatch)

    async def exercise():
        app = dashboard.Dashboard(Engine(), MonitorSnapshot("", 2.0, []), sampling=False)
        app.language = language
        async with app.run_test(size=(50, 20)) as pilot:
            await pilot.press("f2", "f3")
            quota = tasks.Task(app.pages[2], "Quota", True, "quota")
            config = tasks.Task(app.pages[2], "Config", False, "config")
            library = tasks.Task(app.pages[3], "Library", True, "read")
            quota.progress("Checking")
            library.progress("Scanning")
            active = (quota, config, library)
            monkeypatch.setattr(dashboard, "running", lambda _: active)
            app._show_progress()
            await pilot.pause()

            summary = app.query_one("#deck-summary", Static)
            rendered = app.screen._compositor.render_strips()
            lines = [rendered[row].text for row in range(summary.region.y, summary.region.bottom)]
            assert any("F2 Quota" in line and "Checking" in line for line in lines)
            assert any("F2 Config" in line for line in lines)
            assert any("F3 Library" in line and "Ctrl+K" in line for line in lines)

            app.query_one("#library-workspace", Input).focus()
            await pilot.press("ctrl+k")
            assert library.stop.is_set() and not quota.stop.is_set()
            await pilot.press("f1", "ctrl+k")
            assert not quota.stop.is_set() and not config.stop.is_set()

            await pilot.press("q")
            assert all(task.title in app.screen.explanation for task in active)
            await pilot.press("escape", "q")
            await pilot.click(f"#{quit_choice}")
            assert app._quit_when_ready and not app._monitor_closing
            assert quota.stop.is_set() == (quit_choice == "stop")
            assert not config.stop.is_set()

            active = (config,)
            app._show_progress()
            assert not app._monitor_closing
            active = ()
            app._show_progress()
            assert app._monitor_closing

    asyncio.run(exercise())


def test_managed_context_uses_only_validated_frontend_group(monkeypatch):
    from types import SimpleNamespace

    process = SimpleNamespace(pid=42, identity=SimpleNamespace(start_time=7))
    monkeypatch.setattr(dashboard.ProcReader, "identity", lambda self, pid: process.identity)
    for raw, label in [
        (b"CODEXDECK_ROTATION_GROUP=demo", ""),
        (b"CODEXDECK_MANAGED=1\0CODEXDECK_ROTATION_GROUP=demo", "Auto · demo"),
        (b"CODEXDECK_MANAGED=1\0CODEXDECK_ROTATION_GROUP=/bad", "Auto"),
    ]:
        monkeypatch.setattr(dashboard.Path, "read_bytes", lambda self: raw)
        assert dashboard._managed(process) == label
    monkeypatch.setattr(dashboard.ProcReader, "identity", lambda self, pid: None)
    assert dashboard._managed(process) == ""


def test_first_f2_key_dismisses_animation_and_preserves_page_navigation(tmp_path, monkeypatch):
    from codex_auto.rotation import RotationState

    _setup_sandbox(tmp_path, monkeypatch)
    state = RotationState(tmp_path / "state")
    state.set_group("work", [".codex"])
    state.select("work")

    async def exercise():
        app = dashboard.Dashboard(
            Engine(), MonitorSnapshot("", 2.0, []), sampling=False, startup_animation=True,
        )
        app.STARTUP_DURATION = 30
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.press("f2")
            await pilot.pause()
            assert app.page == 2 and not app._startup_visible
            await pilot.press("comma")
            assert app.page == 2 and app.pages[2]._view.group is None
            await pilot.press("full_stop")
            assert app.pages[2]._view.group == "work"
            await pilot.press("right_square_bracket")
            assert app.page == 3

    asyncio.run(exercise())


@pytest.mark.parametrize("width,height", [(80, 24), (50, 20)])
def test_dashboard_en_nav_no_clipping_localized_quota_and_unified_counts(
    width, height, tmp_path, monkeypatch,
):
    from codexdeck.models import (
        CodexPaths,
        InstanceSnapshot,
        NetworkEvidence,
        NetworkState,
        ProcessInfo,
        SessionHealth,
        SilenceAssessment,
        SilenceState,
    )
    from codexdeck.preferences import CodexDeckPreferences

    _setup_sandbox(tmp_path, monkeypatch)
    stalled = SessionHealth(
        instance_id="i1",
        session_id="s-stalled",
        process=ProcessInfo(
            identity=ProcessIdentity(pid=4242, start_time=100),
            ppid=1,
            command="codex",
            elapsed_seconds=60,
            cpu_percent=0.0,
            process_state="S",
            wait_channel="ep_poll",
            args="codex",
            role="interactive",
            cwd=str(tmp_path),
            instance_id="i1",
            session_id="s-stalled",
        ),
        network=NetworkEvidence(state=NetworkState.STALLED),
        silence=SilenceAssessment(state=SilenceState.STALL_SUSPECT),
    )
    home = tmp_path / ".codex"
    paths = CodexPaths(
        codex_home=home,
        sqlite_home=home,
        state_db=home / "state_5.sqlite",
        log_db=home / "logs_1.sqlite",
        session_index=home / "session_index.jsonl",
        sessions_dir=home / "sessions",
    )
    snapshot = MonitorSnapshot(
        "",
        2.0,
        [
            InstanceSnapshot(
                instance_id="i1",
                paths=paths,
                display_codex_home=str(home),
                display_sqlite_home=str(home),
                discovery_method="default",
                sessions=[stalled],
            )
        ],
    )

    async def exercise():
        app = dashboard.Dashboard(
            Engine(),
            snapshot,
            sampling=False,
            preferences=CodexDeckPreferences(language="en", startup_animation=False),
        )
        async with app.run_test(size=(width, height)) as pilot:
            await pilot.pause()
            app._show_progress()
            await pilot.pause()
            f4 = app.query_one("#deck-f4", Button)
            count = app.query_one("#deck-count", Static)
            assert f4.region.right <= width
            assert count.content_size.width > 0
            capsule = str(count.content)
            assert not any("\u4e00" <= ch <= "\u9fff" for ch in capsule), capsule
            assert ("!1" in capsule) if width < 74 else ("Pend 1" in capsule)

    asyncio.run(exercise())


def test_dashboard_palette_wrapping_no_duplicate_help_and_config_sync(tmp_path, monkeypatch):
    from codexdeck.preferences import CodexDeckPreferences

    _setup_sandbox(tmp_path, monkeypatch)

    async def exercise():
        app = dashboard.Dashboard(
            Engine(),
            MonitorSnapshot("", 2.0, []),
            sampling=False,
            preferences=CodexDeckPreferences(language="en", startup_animation=False),
        )
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            cmds = app.deck_palette_commands()
            titles = [title for title, _, _ in cmds]
            assert titles.count("Management Controls Help") == 0
            assert sum("Control Reference" in title for title in titles) == 1
            assert "Maintenance · Config sync" in titles

            await pilot.press("f2")
            await pilot.pause()
            assert app.page == 2
            search_cb = next(cb for title, _, cb in cmds if "Search sessions" in title)
            res = search_cb()
            if asyncio.iscoroutine(res):
                await res
            await pilot.pause()
            assert app.page == 1
            search_input = app.query_one("#search", Input)
            assert search_input.has_focus and search_input.is_on_screen

    asyncio.run(exercise())


def test_dashboard_too_small_focus_recovery_settings_on_f4_and_guide_dialog(tmp_path, monkeypatch):
    from codexdeck.presentation.tui.controls import SettingsScreen

    from codexdeck_management.i18n import HELP_SECTIONS, MAINT, SHELL
    from codexdeck_management.page_help import GuideDialog

    _setup_sandbox(tmp_path, monkeypatch)
    for lang in ("zh", "en"):
        hints = dict((k, trig) for k, _, trig in SHELL[lang]["default_page_hints"])
        assert hints["[]"] == "right_square_bracket"
        f4_section = HELP_SECTIONS[lang][3][1]
        assert any(k == "c" for k, _ in f4_section)
        f3_section = HELP_SECTIONS[lang][2][1]
        assert any(k == "y / Y" for k, _ in f3_section)
    assert "  " not in MAINT["zh"]["env_loading"]
    assert "检测 编辑器" not in MAINT["zh"]["env_loading"]

    async def exercise():
        app = dashboard.Dashboard(Engine(), MonitorSnapshot("", 2.0, []), sampling=False)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await pilot.press("f4")
            await pilot.pause(0.2)
            assert app.page == 4

            # Press s on F4 -> opens SettingsScreen
            await pilot.press("s")
            await pilot.pause()
            assert isinstance(app.screen, SettingsScreen)
            await pilot.press("escape")
            await pilot.pause()
            assert app.screen is app.default_screen

            # Resize to too-small and back -> focus stays on visible F4 page, not hidden #session-list
            await pilot.resize_terminal(45, 18)
            await pilot.pause()
            assert app.default_screen.has_class("too-small")
            await pilot.resize_terminal(100, 30)
            await pilot.pause()
            assert app.page == 4
            assert app.focused is not None
            assert app.focused.id != "session-list"
            assert app.focused.is_on_screen

            # GuideDialog supports j/k scroll and q close
            long_text = "\n".join(f"Line {i}" for i in range(40))
            app.push_screen(GuideDialog("Guide", long_text))
            await pilot.pause()
            assert isinstance(app.screen, GuideDialog)
            await pilot.press("j", "j", "k")
            await pilot.pause()
            await pilot.press("q")
            await pilot.pause()
            assert app.screen is app.default_screen

            # F4 embedded Shared Config sub-tab: 'c' switches inline, Esc -> Tab 1 -> Esc -> F1
            page = app.query_one("#deck-maintenance", MaintenancePage)
            await pilot.press("c")
            await pilot.pause()
            assert app.page == 4 and app.screen is app.default_screen
            assert page.active_tab == "config"
            await pilot.press("escape")
            await pilot.pause()
            assert app.page == 4 and page.active_tab == "tools"
            await pilot.press("escape")
            await pilot.pause()
            assert app.page == 1

            # Palette 'Maintenance · Config sync' switches directly to F4 Tab 2
            app.language = "en"
            app._on_language_changed()
            await pilot.pause()
            cfg_cb = next(
                cb for title, _, cb in app.deck_palette_commands()
                if title == "Maintenance · Config sync"
            )
            res = cfg_cb()
            if asyncio.iscoroutine(res):
                await res
            await pilot.pause()
            assert app.page == 4 and app.screen is app.default_screen
            assert page.active_tab == "config"

    asyncio.run(exercise())


def test_single_home_top_bar_declutter_and_multi_home_restore(tmp_path, monkeypatch):
    import json
    import time

    from codexdeck.preferences import CodexDeckPreferences

    from codex_auto.homes import create_home
    from codex_auto.rotation import RotationState

    _setup_sandbox(tmp_path, monkeypatch)

    async def exercise():
        for lang, forbidden_group, forbidden_quota in (
            ("zh", "全部 Home", "5h 未知"),
            ("en", "All Homes", "5h unknown"),
        ):
            app = dashboard.Dashboard(
                Engine(),
                MonitorSnapshot("", 2.0, []),
                sampling=False,
                preferences=CodexDeckPreferences(language=lang, startup_animation=False),
            )
            async with app.run_test(size=(120, 30)) as pilot:
                await pilot.pause()
                app._summary_at = 0
                app._show_progress()
                await pilot.pause()
                capsule = str(app.query_one("#deck-count", Static).content)
                assert forbidden_group not in capsule
                assert forbidden_quota not in capsule
                assert "5h " not in capsule

        # Known quota on single Home shows quota badge.
        (tmp_path / "state").mkdir(parents=True, exist_ok=True)
        reset = int(time.time()) + 1800
        (tmp_path / "state" / "home-wake.json").write_text(json.dumps({
            ".codex": {"status": {"short": {"reset": reset, "used": 25}, "week": {"reset": reset, "used": 10}}},
        }))
        app_known = dashboard.Dashboard(Engine(), MonitorSnapshot("", 2.0, []), sampling=False)
        async with app_known.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            app_known._summary_at = 0
            app_known._show_progress()
            await pilot.pause()
            assert "5h 75%" in str(app_known.query_one("#deck-count", Static).content)

        (tmp_path / "state" / "home-wake.json").write_text(json.dumps({
            ".codex": {"status": {"short": None, "week": {"reset": reset, "used": 10},
                                  "incomplete": False}},
        }))
        app_week = dashboard.Dashboard(Engine(), MonitorSnapshot("", 2.0, []), sampling=False)
        async with app_week.run_test(size=(120, 30)) as pilot:
            for width in (120, 84):
                await pilot.resize_terminal(width, 30)
                await pilot.pause()
                app_week._summary_at = 0
                app_week._show_progress()
                await pilot.pause()
                capsule = str(app_week.query_one("#deck-count", Static).content)
                assert "周 90%" in capsule and "5h" not in capsule

        # Multi-Home shows quota badge even without a group or when quota is unknown.
        (tmp_path / "state" / "home-wake.json").unlink()
        create_home("work")
        app_multi_nogrp = dashboard.Dashboard(Engine(), MonitorSnapshot("", 2.0, []), sampling=False)
        async with app_multi_nogrp.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            app_multi_nogrp._summary_at = 0
            app_multi_nogrp._show_progress()
            await pilot.pause()
            capsule = str(app_multi_nogrp.query_one("#deck-count", Static).content)
            assert "全部 Home · 5h 未知" in capsule

        state = RotationState(tmp_path / "state")
        state.set_group("primary", [".codex", "work"])
        state.select("primary")
        app_multi = dashboard.Dashboard(Engine(), MonitorSnapshot("", 2.0, []), sampling=False)
        async with app_multi.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            app_multi._summary_at = 0
            app_multi._show_progress()
            await pilot.pause()
            capsule = str(app_multi.query_one("#deck-count", Static).content)
            assert "primary · 5h 未知" in capsule

    asyncio.run(exercise())


def test_unified_help_prepends_active_page_guide_on_all_pages(tmp_path, monkeypatch):
    from codexdeck.presentation.tui.controls import ControlsScreen

    _setup_sandbox(tmp_path, monkeypatch)

    async def exercise():
        app = dashboard.Dashboard(Engine(), MonitorSnapshot("", 2.0, []), sampling=False)
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            for lang in ("zh", "en"):
                app.language = lang
                app._on_language_changed()
                for page_num, expected_prefix in ((1, "F1 ·"), (2, "F2 ·"), (3, "F3 ·"), (4, "F4 ·")):
                    await app.action_page(page_num)
                    await pilot.pause()
                    await pilot.press("question_mark")
                    await pilot.pause()
                    assert isinstance(app.screen, ControlsScreen)
                    titles = [str(w.render()) for w in app.screen.query(".control-section-title")]
                    assert titles[0].startswith(expected_prefix)
                    assert len(app.screen.query(".control-section")) >= 2
                    await pilot.press("escape")
                    await pilot.pause()

    asyncio.run(exercise())


def test_deck_count_highlights_active_pending_and_issues_only(tmp_path, monkeypatch):
    from codexdeck.models import (
        AttentionRequest,
        AttentionState,
        CodexPaths,
        FailureInfo,
        InstanceSnapshot,
        ProcessInfo,
        SessionHealth,
    )
    from codexdeck.preferences import CodexDeckPreferences
    from codexdeck.presentation.tui.theme import STATE_COLORS
    from rich.text import Text

    _setup_sandbox(tmp_path, monkeypatch)
    home = tmp_path / ".codex"
    paths = CodexPaths(
        home, home, home / "state_5.sqlite", home / "logs_1.sqlite",
        home / "session_index.jsonl", home / "sessions",
    )

    def make_snap(with_alert: bool) -> MonitorSnapshot:
        proc = ProcessInfo(
            ProcessIdentity(101, 1), 1, "codex", 10, 0.0, "S", "futex", "codex",
            "session", cwd=str(tmp_path), instance_id="i1", session_id="s1",
        )
        sess = SessionHealth(
            "i1", "s1", proc,
            attention_request=AttentionRequest(AttentionState.APPROVAL) if with_alert else None,
            current_failure=FailureInfo("err", "fail") if with_alert else None,
        )
        inst = InstanceSnapshot(
            instance_id="i1", paths=paths, display_codex_home="default",
            display_sqlite_home="default", discovery_method="test",
            processes=[proc], sessions=[sess],
        )
        return MonitorSnapshot("", 2.0, [inst])

    async def exercise():
        calm_app = dashboard.Dashboard(
            Engine(), make_snap(False), sampling=False,
            preferences=CodexDeckPreferences(language="zh", startup_animation=False),
        )
        async with calm_app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            calm_app._show_progress()
            await pilot.pause()
            content = calm_app.query_one("#deck-count", Static).content
            assert isinstance(content, Text)
            assert all("bold" not in str(s.style) for s in content.spans)

        for lang, pend_tok, err_tok in (("zh", "待处理 1", "异常 1"), ("en", "Pending 1", "Issues 1")):
            alert_app = dashboard.Dashboard(
                Engine(), make_snap(True), sampling=False,
                preferences=CodexDeckPreferences(language=lang, startup_animation=False),
            )
            async with alert_app.run_test(size=(120, 30)) as pilot:
                await pilot.pause()
                alert_app._show_progress()
                await pilot.pause()
                content = alert_app.query_one("#deck-count", Static).content
                assert isinstance(content, Text)
                styles = {content.plain[s.start : s.end]: str(s.style) for s in content.spans}
                assert f"bold {STATE_COLORS['warning']}" in styles[pend_tok]
                assert f"bold {STATE_COLORS['error']}" in styles[err_tok]

    asyncio.run(exercise())
