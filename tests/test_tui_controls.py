"""Shortcut help, startup and bilingual settings."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from rich.cells import cell_len
from textual.command import CommandPalette
from textual.widgets import DataTable, Input, RichLog, Select, Static, Switch

from codexdeck.models import (
    AttentionRequest,
    AttentionState,
    FailureInfo,
    MonitorSnapshot,
    NormalizedEvent,
    TerminalCapability,
    TerminalChunk,
    TerminalSessionSummary,
)
from codexdeck.preferences import CodexDeckPreferences
from codexdeck.presentation.tui.controls import ShortcutKey, footer_hints
from codexdeck.presentation.tui.i18n import t
from codexdeck.presentation.tui.navigation import _session_heading
from codexdeck.presentation.tui.terminal_panel import TerminalPanel
from codexdeck.presentation.tui.textual_app import (
    CodexDeckApp,
    ControlsScreen,
    SessionInspector,
    SettingsScreen,
    ShortcutFooter,
    StartupOverlay,
    binding_key_label,
    keyboard_reference,
    startup_renderable,
    timeline_entries,
)
from codexdeck.presentation.tui.theme import (
    LIGHT_STATE_COLORS,
    STATE_COLORS,
    THEME_ORDER,
    state_colors,
)
from tests.test_tui import PROJECT_ROOT, FakeEngine, _kind, make_snapshot, render_plain


class ControlsTests(unittest.IsolatedAsyncioTestCase):
    """Shortcut help, startup and bilingual settings."""

    async def test_removed_display_shortcuts_have_no_actions(self) -> None:
        snapshot = make_snapshot(1)
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        keys = {binding.key for binding in app.BINDINGS}
        self.assertNotIn("comma", keys)
        self.assertNotIn("a", keys)
        self.assertNotIn("o", keys)
        self.assertNotIn("x", keys)
        self.assertIn("exclamation_mark", keys)
        self.assertIn("y", keys)

        async with app.run_test(size=(120, 36)) as pilot:
            grouped = app.grouped
            await pilot.press(",", "a")
            await pilot.pause()
            self.assertEqual(len(app.screen_stack), 1)
            self.assertEqual(app.grouped, grouped)

    def test_help_and_readme_follow_application_bindings(self) -> None:
        readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
        guide_zh = (PROJECT_ROOT / "docs" / "guide.md").read_text(encoding="utf-8")
        guide_en = (PROJECT_ROOT / "docs" / "guide.en.md").read_text(encoding="utf-8")
        self.assertIn("docs/guide.md", readme)
        reference = keyboard_reference()
        for binding in CodexDeckApp.BINDINGS:
            label = binding_key_label(binding.key)
            self.assertIn(label, reference)
            self.assertIn(f"`{label}`", guide_zh)
        for removed in ("Operational", "Diagnostic", "显示设置", "辅助进程"):
            self.assertNotIn(removed, reference)
        for environment in ("tmux", "VS Code", "普通终端", "SSH", "线索不足"):
            self.assertIn(environment, reference)
        self.assertIn("不接管 PTY", reference)

        reference_en = keyboard_reference("en")
        for binding in CodexDeckApp.BINDINGS:
            label = binding_key_label(binding.key)
            self.assertIn(label, reference_en)
            self.assertIn(f"`{label}`", guide_en)
        self.assertIn("strictly read-only", reference_en)

    async def test_curated_themes_and_light_startup_are_supported(self) -> None:
        snapshot = make_snapshot(1)
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)
        async with app.run_test(size=(120, 30)) as pilot:
            for theme_name in THEME_ORDER:
                app.theme = theme_name
                await pilot.pause()
                self.assertEqual(app.current_theme.name, theme_name)
                colors = state_colors(app.current_theme.dark, theme_name)
                rendered = render_plain(
                    startup_renderable(2, colors=colors, language="en"),
                    width=120,
                )
                self.assertIn("READ-ONLY PROCESS OBSERVATORY", rendered)
            light_text = startup_renderable(1, dark=False, theme_name="textual-light")
            self.assertTrue(any(LIGHT_STATE_COLORS["info"] in span.style for span in light_text.spans))
            self.assertFalse(any("#67d8ff" in span.style or "#1e293b" in span.style for span in light_text.spans))

    async def test_startup_overlay_dismisses_immediately_on_keypress(self) -> None:
        snapshot = make_snapshot(1)
        app = CodexDeckApp(
            FakeEngine(snapshot),
            snapshot,
            sampling=False,
            startup_animation=True,
        )
        app.STARTUP_DURATION = 5.0
        async with app.run_test(size=(120, 30)) as pilot:
            overlay = app.query_one(StartupOverlay)
            self.assertTrue(overlay.display)
            await pilot.press("space")
            await pilot.pause()
            self.assertFalse(overlay.display)

    async def test_startup_overlay_forwards_help_and_settings_keys(self) -> None:
        snapshot = make_snapshot(1)
        for key, screen_type in (("question_mark", ControlsScreen), ("s", SettingsScreen)):
            with self.subTest(key=key):
                app = CodexDeckApp(
                    FakeEngine(snapshot),
                    snapshot,
                    sampling=False,
                    startup_animation=True,
                )
                app.STARTUP_DURATION = 5.0
                async with app.run_test(size=(120, 30)) as pilot:
                    overlay = app.query_one(StartupOverlay)
                    self.assertTrue(overlay.display)
                    await pilot.press(key)
                    await pilot.pause()
                    self.assertFalse(overlay.display)
                    self.assertFalse(app._startup_visible)
                    self.assertIsInstance(app.screen, screen_type)

    async def test_settings_and_reference_by_keyboard_at_minimum_size(self) -> None:
        snapshot = make_snapshot(1)
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)
        async with app.run_test(size=(50, 20)) as pilot:
            await pilot.press("s", "enter", "down", "enter")
            self.assertEqual(app.language, "en")
            await pilot.press("tab", "shift+tab")
            self.assertIs(app.focused, app.screen.query_one("#language-select"))
            await pilot.press("tab", "enter", "down", "enter")
            self.assertEqual(app.theme, THEME_ORDER[1])
            for switch in app.screen.query(Switch):
                previous = switch.value
                await pilot.press("tab", "space")
                self.assertIs(app.focused, switch)
                self.assertNotEqual(switch.value, previous)
            await pilot.press("q", "?")
            scroll = app.screen.query_one("#controls-scroll")
            await pilot.press("j")
            await pilot.pause(0.2)
            self.assertGreater(scroll.scroll_y, 0)
            await pilot.press("enter")
            self.assertIs(app.screen, app.default_screen)

    async def test_bilingual_switching_hook_and_english_surfaces(self) -> None:
        snapshot = make_snapshot(1)
        snapshot.sessions[0].terminal_sessions = [
            TerminalSessionSummary(
                "term-1",
                process_id="501",
                command="sleep 10",
                status="running",
                process_active=True,
                capability=TerminalCapability.POLL_TRANSCRIPT,
            )
        ]

        class HookApp(CodexDeckApp):
            def __init__(self, *args: object, **kwargs: object) -> None:
                super().__init__(*args, **kwargs)  # type: ignore[arg-type]
                self.hook_calls: list[str] = []

            def _on_language_changed(self) -> None:
                self.hook_calls.append(self.language)
                super()._on_language_changed()

        with TemporaryDirectory() as temp:
            pref_file = Path(temp) / "preferences.json"
            app = HookApp(
                FakeEngine(snapshot),
                snapshot,
                sampling=False,
                preferences_file=pref_file,
            )
            async with app.run_test(size=(120, 30)) as pilot:
                await pilot.pause()
                self.assertIn("命令输出 (1)", str(app.query_one("#terminal-tab").render()))
                await pilot.press("s")
                await pilot.pause()
                app.screen.query_one("#language-select", Select).value = "en"
                await pilot.pause()
                self.assertEqual(app.language, "en")
                self.assertEqual(app.hook_calls, ["en"])
                await pilot.press("escape")
                await pilot.pause()
                self.assertIn("Sessions 1", str(app.query_one("#app-header", Static).render()))
                self.assertIn("Output (1)", str(app.query_one("#terminal-tab").render()))
                footer = app.query_one(ShortcutFooter)
                self.assertIn("Sessions", str(footer.query_one(".shortcut-mode").render()))
                self.assertEqual(str(footer.query_one(".shortcut-quit").render()), "q Quit")
                self.assertEqual(json.loads(pref_file.read_text())["language"], "en")

    async def test_next_anomaly_exclamation_and_copy_location_osc52(self) -> None:
        snapshot = make_snapshot(2)
        waiting = snapshot.sessions[1]
        waiting.process.terminal = "pts/4"
        waiting.process.tmux_pane = "%9"
        waiting.attention = AttentionState.APPROVAL
        waiting.attention_request = AttentionRequest(AttentionState.APPROVAL, detail="Confirm")
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            app.selected_session = snapshot.sessions[0]
            await pilot.press("exclamation_mark")
            await pilot.pause()
            self.assertIs(app.selected_session, waiting)
            location_widget = app.query_one("#source-location", Static)
            self.assertTrue(location_widget.display)
            self.assertTrue(location_widget.has_class("highlighted"))
            rendered_loc = str(location_widget.render())
            self.assertIn("PID 1001", rendered_loc)
            self.assertIn("pts/4", rendered_loc)
            self.assertIn("tmux pane %9", rendered_loc)

            copied: list[str] = []
            app.copy_to_clipboard = lambda text: copied.append(text)  # type: ignore[method-assign]
            await pilot.press("y")
            await pilot.pause()
            self.assertEqual(len(copied), 1)
            self.assertIn("/work/repository", copied[0])
            self.assertIn("PID 1001", copied[0])
            self.assertIn("已复制定位", str(app.query_one("#shortcut-status", Static).render()))

    async def test_command_palette_and_shortcut_footer_custom_context(self) -> None:
        snapshot = make_snapshot(1)
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            commands = app.deck_palette_commands()
            self.assertGreaterEqual(len(commands), 10)
            self.assertTrue(all(len(item) == 3 and callable(item[2]) for item in commands))

            await pilot.press("ctrl+p")
            await pilot.pause()
            self.assertIsInstance(app.screen, CommandPalette)
            await pilot.press("escape")
            await pilot.pause()

            footer = app.query_one(ShortcutFooter)
            footer.show_custom_context(
                "额度",
                (("r", "刷新", "r"), ("W", "唤醒", "shift+w")),
                width=100,
                status_text="空闲",
                quit_label="退出",
            )
            await pilot.pause()
            self.assertEqual(str(footer.query_one(".shortcut-mode").render()), "额度")
            rendered = " ".join(str(item.render()) for item in footer.query(".shortcut-key"))
            self.assertIn("r 刷新", rendered)
            self.assertIn("W 唤醒", rendered)
            self.assertEqual(str(footer.query_one("#shortcut-status", Static).render()), "空闲")

    async def test_zero_stray_english_status_in_zh_mode(self) -> None:
        snapshot = make_snapshot(1)
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            status = app.query_one("#shortcut-status", Static)
            self.assertNotIn("READY", str(status.render()))
            await pilot.press("2", "n")
            await pilot.pause()
            self.assertNotIn("NO TERMINAL MATCHES", str(status.render()))
            await pilot.press("z", "escape")
            await pilot.pause()
            self.assertNotIn("ZOOM", str(status.render()))
            self.assertNotIn("RESTORED", str(status.render()))

    def test_timeline_failure_is_not_duplicated_or_reordered(self) -> None:
        session = make_snapshot(1).sessions[0]
        failure = FailureInfo("request_error", "earlier failure", "", "turn-1", 10.0)
        session.events = [
            NormalizedEvent(
                10.0,
                "TURN_FAILED",
                "模型调用失败",
                "earlier failure",
                failure=failure,
            ),
            NormalizedEvent(20.0, "KEEPALIVE", "收到 keepalive", "keepalive"),
        ]
        session.current_failure = failure
        session.latest_failure = failure

        entries = timeline_entries(session)
        self.assertEqual(
            sum(_kind(item) == "TURN_FAILED" for item in entries),
            1,
        )
        self.assertEqual([_kind(item) for item in entries], ["TURN_FAILED"])

        session.current_failure = None
        session.events = [NormalizedEvent(20.0, "KEEPALIVE", "收到 keepalive")]
        self.assertEqual([_kind(item) for item in timeline_entries(session)], [])

    async def test_controls_and_settings_geometry_monochrome_and_close_hints(self) -> None:
        snapshot = make_snapshot(1)
        for lang in ("zh", "en"):
            self.assertIn("q", t("controls.close_hint", lang))
            for size in ((50, 20), (80, 24), (120, 36)):
                prefs = CodexDeckPreferences(language=lang, startup_animation=False)
                app = CodexDeckApp(
                    FakeEngine(snapshot),
                    snapshot,
                    use_color=False,
                    sampling=False,
                    preferences=prefs,
                )
                async with app.run_test(size=size) as pilot:
                    await pilot.pause()
                    await pilot.press("question_mark")
                    await pilot.pause()
                    self.assertIsInstance(app.screen, ControlsScreen)
                    self.assertTrue(app.screen.has_class("monochrome"))
                    hint = app.screen.query_one("#controls-hint")
                    self.assertGreaterEqual(hint.content_size.height, 1)
                    key_box = app.screen.query(".control-key").first()
                    self.assertEqual(key_box.region.width, 13 if size[0] < 72 else 18)
                    self.assertEqual(key_box.content_size.width, 11 if size[0] < 72 else 16)
                    await pilot.press("q")
                    await pilot.pause()
                    self.assertIs(app.screen, app.default_screen)

                    await pilot.press("s")
                    await pilot.pause()
                    self.assertIsInstance(app.screen, SettingsScreen)
                    self.assertTrue(app.screen.has_class("monochrome"))
                    theme_select = app.screen.query_one("#theme-select", Select)
                    self.assertEqual(theme_select.size.height, 3)
                    scroll = app.screen.query_one("#settings-scroll")
                    self.assertLessEqual(theme_select.region.bottom, scroll.content_region.bottom)
                    detail = app.screen.query(".setting-detail").first()
                    self.assertIsNone(detail.styles.max_height)
                    await pilot.press("escape")
                    await pilot.pause()

    async def test_english_startup_empty_snapshot_narrow_header_and_title_nowrap(self) -> None:
        empty = MonitorSnapshot("2026-01-01T00:00:00Z", 2.0, [])
        prefs = CodexDeckPreferences(language="en", startup_animation=False)
        app = CodexDeckApp(FakeEngine(empty), empty, sampling=False, preferences=prefs)
        async with app.run_test(size=(50, 20)) as pilot:
            await pilot.pause()
            header = app.query_one("#app-header", Static)
            header_text = str(header.render())
            self.assertIn("Sess 0", header_text)
            self.assertIn("Hid 0", header_text)
            self.assertLessEqual(cell_len(header_text), header.content_size.width)
            for selector in ("#session-title", "#health-strip", "#activity-tab", "#terminal-tab", "#terminal-header"):
                rendered = str(app.query_one(selector).render())
                self.assertFalse(any("\u4e00" <= ch <= "\u9fff" for ch in rendered), f"Chinese leaked in {selector}: {rendered}")
            placeholder = app.query_one("#terminal-search", Input).placeholder
            self.assertFalse(any("\u4e00" <= ch <= "\u9fff" for ch in placeholder))
            self.assertFalse(app.query_one("#source-location").display)
            self.assertFalse(app.query_one("#session-notice").display)

        populated = make_snapshot(1)
        app2 = CodexDeckApp(FakeEngine(populated), populated, sampling=False, preferences=prefs)
        async with app2.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            inspector = app2.query_one(SessionInspector)
            self.assertIsNotNone(inspector._session_title_value)
            assert inspector._session_title_value is not None
            self.assertTrue(inspector._session_title_value.no_wrap)

    async def test_dense_terminal_layout_and_wrapped_search_scroll(self) -> None:
        snapshot = make_snapshot(1)
        session = snapshot.sessions[0]
        long_lines = "\n".join(
            [f"filler-{i} " + ("x" * 70) for i in range(12)] + ["needle-target-line"]
        )
        session.terminal_sessions = [
            TerminalSessionSummary(
                terminal_id="t1",
                process_id="101",
                status="running",
                process_active=True,
                command="python worker.py",
                cwd="/work/repo",
                chunks=[TerminalChunk("s1", 1, "stdout", long_lines)],
            ),
            TerminalSessionSummary(
                terminal_id="t2",
                process_id="102",
                status="running",
                process_active=True,
                command="pytest -q",
                cwd="/work/repo",
                chunks=[TerminalChunk("s2", 1, "stdout", "running")],
            ),
        ]
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)
        async with app.run_test(size=(50, 20)) as pilot:
            await pilot.pause()
            await pilot.press("2")
            await pilot.pause()
            panel = app.query_one(TerminalPanel)
            # Select first terminal (t1) with wrapped lines
            table = app.query_one("#terminal-list", DataTable)
            table.move_cursor(row=0)
            await pilot.pause()
            panel.action_search()
            await pilot.pause()
            search = app.query_one("#terminal-search", Input)
            self.assertEqual(search.region.height, 1)
            self.assertEqual(table.region.height, 2)
            output = app.query_one("#terminal-output", RichLog)
            self.assertGreaterEqual(output.region.height, 3)

            search.value = "needle-target-line"
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()
            self.assertEqual(len(panel._match_rows), 1)
            logical = panel._match_rows[0]
            visual = panel._row_visual_offsets[logical]
            self.assertGreater(visual, logical)
            self.assertGreaterEqual(output.scroll_y, visual - output.size.height)

    async def test_shortcut_footer_narrow_no_stub_and_direct_quit_from_input(self) -> None:
        for lang in ("zh", "en"):
            self.assertNotIn("?", [k for k, _, _ in footer_hints("search", lang)])

        snapshot = make_snapshot(1)
        prefs = CodexDeckPreferences(language="en", startup_animation=False)
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False, preferences=prefs)
        async with app.run_test(size=(50, 20)) as pilot:
            await pilot.pause()
            footer = app.query_one(ShortcutFooter)
            footer.show_custom_context(
                "Library",
                (("Space", "Mark", "space"), ("e", "Branch", "e"), ("E", "All", "E")),
                width=50,
                status_text="",
                quit_label="Quit",
            )
            await pilot.pause()
            footer.set_status("Following output")
            await pilot.pause()
            status = footer.query_one("#shortcut-status", Static)
            quit_btn = footer.query_one(".shortcut-quit", ShortcutKey)
            self.assertEqual(str(status.render()), "")
            self.assertLessEqual(status.region.right, quit_btn.region.x)

            footer.show_custom_context("F2", (("?", "Help", "question_mark"),), width=50)
            await pilot.pause()
            self.assertIn("?", [button.key for button in footer.query(ShortcutKey)])
            footer.show_custom_context(
                "F2", (("?", "Help", "question_mark"),), width=50, quit_key="F1→q"
            )
            await pilot.pause()
            self.assertEqual(footer.query_one(".shortcut-quit", ShortcutKey).key, "F1→q")
            footer.show_context("navigation", width=140, back_available=False, status_text="First")
            await pilot.pause()
            footer.show_context("navigation", width=140, back_available=False, status_text="Updated")
            self.assertEqual(str(footer.query_one("#shortcut-status", Static).render()), "Updated")

            # Clicking Quit while #search Input is focused must exit instead of typing 'q'
            await pilot.press("slash")
            await pilot.pause()
            search = app.query_one("#search", Input)
            self.assertTrue(search.has_focus)
            quit_btn = footer.query_one(".shortcut-quit", ShortcutKey)
            self.assertEqual(quit_btn.key, "Enter→q")
            quit_btn.on_mouse_down()
            await pilot.pause()
            self.assertEqual(search.value, "")
            self.assertTrue(app._monitor_closing)

    def test_deep_subagent_heading_preserves_title_width(self) -> None:
        for lang in ("en", "zh"):
            heading = _session_heading(
                width=32,
                colors=STATE_COLORS,
                indent="      └ ",
                marker="●",
                marker_color=STATE_COLORS["success"],
                title="DeepSubagentTitleCheck",
                muted=False,
                branch_key="b1",
                branch_open=True,
                agent_count=12,
                agent_attention=3,
                language=lang,
            )
            plain = heading.plain
            self.assertLessEqual(cell_len(plain), 32)
            self.assertIn("DeepSub", plain)
            self.assertIn("12", plain)
            self.assertIn("?3", plain)

    async def test_f1_empty_onboarding_footer_enter_and_subtle_follow_status(self) -> None:
        empty = MonitorSnapshot("2026-01-01T00:00:00Z", 2.0, [])
        for lang, step1, enter_label, follow_label in (
            ("zh", "codex-auto", "Enter 打开", "· 跟随末尾"),
            ("en", "codex-auto", "Enter Open", "· Following"),
        ):
            with self.subTest(lang=lang):
                prefs = CodexDeckPreferences(language=lang, startup_animation=False)
                app = CodexDeckApp(FakeEngine(empty), empty, sampling=False, preferences=prefs)
                async with app.run_test(size=(120, 30)) as pilot:
                    await pilot.pause()
                    log = app.query_one("#activity-panel", RichLog)
                    self.assertEqual(len(log.lines), 4)
                    rendered_log = "\n".join(line.text for line in log.lines)
                    self.assertIn(step1, rendered_log)
                    self.assertIn("F2", rendered_log)
                    self.assertIn("F3", rendered_log)
                    self.assertIn("?", rendered_log)

                    footer = app.query_one(ShortcutFooter)
                    hints = " ".join(str(item.render()) for item in footer.query(".shortcut-key"))
                    self.assertNotIn(enter_label, hints)
                    status = footer.query_one("#shortcut-status", Static)
                    self.assertEqual(str(status.render()), follow_label)
                    self.assertTrue(status.has_class("status-follow"))

                    # Populating a session removes the empty-state card and restores Enter hint.
                    populated = make_snapshot(1)
                    app._apply_snapshot(populated)
                    await pilot.pause()
                    await pilot.pause()
                    rendered_after = "\n".join(line.text for line in log.lines)
                    self.assertNotIn("codex-auto", rendered_after)
                    hints_after = " ".join(str(item.render()) for item in footer.query(".shortcut-key"))
                    self.assertIn(enter_label, hints_after)

                    # ControlsScreen supports prepend_sections while preserving readonly note.
                    app.push_screen(
                        ControlsScreen(
                            version="1.0.0",
                            language=lang,
                            prepend_sections=(("Guide", (("1. Test", "Step one"),)),),
                        )
                    )
                    await pilot.pause()
                    self.assertIsInstance(app.screen, ControlsScreen)
                    titles = [str(w.render()) for w in app.screen.query(".control-section-title")]
                    self.assertEqual(titles[0], "Guide")
                    self.assertEqual(len(app.screen.query("#controls-readonly-note")), 1)
                    await pilot.press("escape")
                    await pilot.pause()

    async def test_footer_keeps_help_visible_at_80x24_and_settings_switch_classes(self) -> None:
        snapshot = make_snapshot(1)
        for lang, expected_help in (("zh", "? 帮助"), ("en", "? Help")):
            with self.subTest(lang=lang):
                prefs = CodexDeckPreferences(
                    language=lang, startup_animation=False, group_sessions=True,
                )
                app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False, preferences=prefs)
                async with app.run_test(size=(80, 24)) as pilot:
                    await pilot.pause()
                    footer = app.query_one(ShortcutFooter)
                    rendered = " ".join(str(item.render()) for item in footer.query(".shortcut-key"))
                    self.assertIn(expected_help, rendered)

                    await pilot.press("s")
                    await pilot.pause()
                    grouped_state = (
                        app.screen.query_one("#group-sessions-switch")
                        .parent.query_one(".switch-state", Static)  # type: ignore[union-attr]
                    )
                    startup_state = (
                        app.screen.query_one("#startup-animation-switch")
                        .parent.query_one(".switch-state", Static)  # type: ignore[union-attr]
                    )
                    self.assertTrue(grouped_state.has_class("is-on"))
                    self.assertFalse(grouped_state.has_class("is-off"))
                    self.assertTrue(startup_state.has_class("is-off"))
                    self.assertFalse(startup_state.has_class("is-on"))
                    app.screen.query_one("#startup-animation-switch", Switch).value = True
                    await pilot.pause()
                    self.assertTrue(startup_state.has_class("is-on"))
                    self.assertFalse(startup_state.has_class("is-off"))
                    app.screen.query_one("#language-select", Select).value = "en" if lang == "zh" else "zh"
                    await pilot.pause()
                    self.assertTrue(startup_state.has_class("is-on"))
                    self.assertFalse(startup_state.has_class("is-off"))
                    await pilot.press("escape")
