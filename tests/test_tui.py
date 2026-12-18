from __future__ import annotations

import io
import json
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from rich.cells import cell_len
from rich.console import Console

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from textual.app import ComposeResult  # noqa: E402
from textual.command import CommandPalette  # noqa: E402
from textual.css.query import NoMatches  # noqa: E402
from textual.filter import NoColor  # noqa: E402
from textual.widgets import (  # noqa: E402
    ContentSwitcher,
    DataTable,
    Input,
    ListView,
    RichLog,
    Select,
    Static,
    Switch,
    Tabs,
)

from codexdeck.codex.thread_relations import ThreadAncestor, ThreadRelation  # noqa: E402
from codexdeck.models import (  # noqa: E402
    AttentionRequest,
    AttentionState,
    AxisCompleteness,
    CodexPaths,
    CompactionSummary,
    CurrentOperationSummary,
    DiagnosisFinding,
    FailureInfo,
    InstanceSnapshot,
    LifecycleState,
    MonitorSnapshot,
    NetworkEvidence,
    NetworkState,
    NormalizedEvent,
    ProcessIdentity,
    ProcessInfo,
    RecoveryState,
    SessionCompleteness,
    SessionHealth,
    TerminalCapability,
    TerminalChunk,
    TerminalSessionSummary,
    TokenUsageSummary,
    UnparsedPayload,
)
from codexdeck.preferences import CodexDeckPreferences  # noqa: E402
from codexdeck.presentation.tui.controls import ShortcutKey, footer_hints  # noqa: E402
from codexdeck.presentation.tui.diagnosis import (  # noqa: E402
    _diagnosis_details_renderable,
    _diagnosis_renderable,
)
from codexdeck.presentation.tui.i18n import t  # noqa: E402
from codexdeck.presentation.tui.navigation import (  # noqa: E402
    _session_heading,
    navigation_items,
    thread_branch_key,
)
from codexdeck.presentation.tui.sampling import SamplingCoordinator  # noqa: E402
from codexdeck.presentation.tui.terminal_panel import TerminalPanel  # noqa: E402
from codexdeck.presentation.tui.textual_app import (  # noqa: E402
    CodexDeckApp,
    ControlsScreen,
    NavigationItem,
    SampleCompleted,
    SessionInspector,
    SettingsScreen,
    ShortcutFooter,
    StartupOverlay,
    _timeline_line,
    binding_key_label,
    ensure_wt_truecolor,
    keyboard_reference,
    run_textual_tui,
    session_hidden_label,
    session_marker,
    session_status,
    startup_renderable,
    timeline_entries,
    user_notice,
)
from codexdeck.presentation.tui.theme import (  # noqa: E402
    CUSTOM_THEMES,
    LIGHT_STATE_COLORS,
    STATE_COLORS,
    THEME_ORDER,
    THEME_STATE_COLORS,
    state_colors,
)
from codexdeck.state_machine import SessionStateMachine  # noqa: E402


def render_plain(renderable: object, width: int = 120) -> str:
    output = io.StringIO()
    Console(width=width, file=output, color_system=None).print(renderable)
    return output.getvalue()


class SamplingCoordinatorTests(unittest.TestCase):
    def test_coordinates_fast_full_and_manual_samples(self) -> None:
        coordinator = SamplingCoordinator.starting_at(2.0, 10.0)

        self.assertFalse(coordinator.begin_due(10.1))
        self.assertIsNone(coordinator.begin_due(12.0))
        coordinator.finish()

        self.assertTrue(coordinator.begin_due(12.0))
        self.assertEqual(coordinator.next_full_at, 14.0)
        coordinator.finish()

        self.assertTrue(coordinator.begin_manual(13.0))
        self.assertEqual(coordinator.next_full_at, 15.0)
        coordinator.finish()

        self.assertTrue(coordinator.begin_initial())
        self.assertFalse(coordinator.begin_initial())

    def test_single_jitter_does_not_degrade_and_consecutive_overdue_does(self) -> None:
        coordinator = SamplingCoordinator.starting_at(2.0, 10.0, wall_now=100.0)
        self.assertFalse(coordinator.begin_due(10.0))
        coordinator.finish(10.15)
        self.assertFalse(coordinator.summary(10.15).degraded)

        self.assertFalse(coordinator.begin_due(10.2))
        self.assertIsNone(coordinator.begin_due(10.31))
        self.assertIsNone(coordinator.begin_due(10.42))
        summary = coordinator.summary(10.42)
        self.assertTrue(summary.degraded)
        self.assertEqual(summary.reason, "consecutive_sample_overdue")
        self.assertEqual(summary.skipped_ticks, 2)
        self.assertGreater(summary.worker_in_flight_age_seconds, 0.2)

    def test_successful_sample_recovers_and_manual_full_resets_schedule(self) -> None:
        coordinator = SamplingCoordinator.starting_at(2.0, 10.0, wall_now=100.0)
        self.assertFalse(coordinator.begin_due(10.0))
        self.assertIsNone(coordinator.begin_due(10.2))
        self.assertIsNone(coordinator.begin_due(10.3))
        coordinator.finish(10.31)

        self.assertTrue(coordinator.begin_manual(10.4))
        coordinator.finish(10.5)
        summary = coordinator.summary(10.5)
        self.assertFalse(summary.degraded)
        self.assertEqual(summary.sample_kind, "manual_full")
        self.assertEqual(coordinator.next_full_at, 12.4)
        self.assertAlmostEqual(summary.last_success_at or 0.0, 100.5)


def make_snapshot(count: int = 3) -> MonitorSnapshot:
    home = Path("/tmp/codex-home")
    paths = CodexPaths(
        home,
        home,
        home / "state.db",
        home / "log.db",
        home / "index",
        home / "sessions",
    )
    sessions: list[SessionHealth] = []
    processes: list[ProcessInfo] = []
    for index in range(count):
        process = ProcessInfo(
            ProcessIdentity(1000 + index, index + 1),
            1,
            "codex",
            index,
            0.0,
            "S",
            "futex",
            "codex",
            "session",
            cwd="/work/repository",
            instance_id="home",
            session_id=f"session-{index}",
            session_title=f"Session {index}",
            model="gpt-test",
        )
        processes.append(process)
        sessions.append(
            SessionHealth(
                "home",
                f"session-{index}",
                process,
                LifecycleState.GENERATING,
                network=NetworkEvidence(NetworkState.ACTIVE, "正在接收数据"),
            )
        )
    instance = InstanceSnapshot(
        "home",
        paths,
        "CODEX_HOME",
        "CODEX_HOME",
        "test",
        processes=processes,
        sessions=sessions,
    )
    return MonitorSnapshot("2026-07-16T10:20:30+08:00", 2.0, [instance])


class FakeMachine:
    lookback_seconds = 900


class FakeEngine:
    interval = 999.0
    machine = FakeMachine()

    def __init__(self, snapshot: MonitorSnapshot) -> None:
        self.snapshot = snapshot
        self.pinned: SessionHealth | None = None
        self.baselines = 0
        self.full_samples = 0
        self.event_samples = 0

    def baseline(self) -> None:
        self.baselines += 1

    def pin_session(self, session: SessionHealth | None) -> None:
        self.pinned = session

    def sample(self) -> MonitorSnapshot:
        self.full_samples += 1
        return self.snapshot

    def prepare_initial_snapshot(self) -> MonitorSnapshot:
        self.baseline()
        return self.sample()

    def refresh_events(self, snapshot: MonitorSnapshot) -> MonitorSnapshot:
        self.event_samples += 1
        return snapshot


class TextualTuiTests(unittest.IsolatedAsyncioTestCase):
    async def test_thread_tree_pilot_hides_internal_threads_and_reveals_agent_attention(
        self,
    ) -> None:
        snapshot = make_snapshot(6)
        main, child, grandchild, side, side_child, guardian = snapshot.sessions
        child.process.cwd = "/another-workspace"
        child.process.thread_relation = ThreadRelation(parent_id=main.session_id, kind="subagent")
        grandchild.process.thread_relation = ThreadRelation(
            parent_id=child.session_id, kind="subagent",
        )
        side.process.thread_relation = ThreadRelation(kind="sidechat")
        side_child.process.thread_relation = ThreadRelation(
            parent_id=side.session_id, kind="subagent",
        )
        guardian.process.thread_relation = ThreadRelation(kind="guardian_review")
        for session in (grandchild, side, side_child, guardian):
            session.attention_request = AttentionRequest(AttentionState.APPROVAL)
            session.attention = AttentionState.APPROVAL
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            listing = app.query_one("#session-list", ListView)
            listing.focus()

            def rows() -> list[NavigationItem]:
                return [item for item in listing.children if isinstance(item, NavigationItem)]

            self.assertEqual([item.session_key for item in rows() if item.session_key], [main.key])
            self.assertIn("子代理 2", rows()[-1]._content.plain)
            self.assertIn("待处理 1", str(app.query_one("#app-header").render()))
            await pilot.press("space")
            self.assertEqual(
                [item.session_key for item in rows() if item.session_key], [main.key, child.key]
            )
            await pilot.press("]")
            self.assertIs(app.selected_session, grandchild)
            self.assertEqual(
                [item.session_key for item in rows() if item.session_key],
                [main.key, child.key, grandchild.key],
            )
            await pilot.press("h")
            self.assertNotIn(side.key, [item.session_key for item in rows()])
            self.assertNotIn(side_child.key, [item.session_key for item in rows()])
            self.assertNotIn(guardian.key, [item.session_key for item in rows()])

            search = app.query_one("#search", Input)
            search.value = "Session 2"
            await pilot.pause()
            self.assertEqual(
                [item.session_key for item in rows() if item.session_key],
                [main.key, child.key, grandchild.key],
            )
            search.value = "Session 3"
            await pilot.pause()
            self.assertFalse(rows())
            search.value = "Session 5"
            await pilot.pause()
            self.assertFalse(rows())

    def test_navigation_places_historical_parent_and_unresolved_agents(self) -> None:
        snapshot = make_snapshot(3)
        instance = snapshot.instances[0]
        child, orphan, cycle = snapshot.sessions
        instance.thread_ancestors["parent"] = ThreadAncestor(
            ThreadRelation(), "Archived parent", "/workspace-a",
        )
        child.process.thread_relation = ThreadRelation(parent_id="parent", kind="subagent")
        orphan.process.thread_relation = ThreadRelation(parent_id="missing", kind="subagent")
        cycle.process.thread_relation = ThreadRelation(parent_id=cycle.session_id, kind="subagent")
        rows = navigation_items(
            snapshot, grouped=True, query="Session", show_hidden=True, collapsed=set(),
        )
        self.assertEqual([item.session_key for item in rows if item.session_key],
                         [child.key, orphan.key, cycle.key])
        rendered = "\n".join(row._content.plain for row in rows)
        self.assertIn("Archived parent", rendered)
        self.assertIn("未归属 Subagent", rendered)

        visible_rows = navigation_items(
            snapshot, grouped=True, query="Session", show_hidden=False, collapsed=set(),
        )
        self.assertEqual(
            {item.session_key for item in visible_rows if item.session_key},
            {child.key, orphan.key, cycle.key},
        )
        self.assertNotIn("Archived parent", "\n".join(row._content.plain for row in visible_rows))

    def test_thread_grouping_keeps_instance_and_ambiguous_parent_boundaries(self) -> None:
        snapshot = make_snapshot(4)
        main, agent, conflicting, hidden = snapshot.sessions
        agent.process.thread_relation = ThreadRelation(parent_id=main.session_id, kind="subagent")
        conflicting.process.thread_relation = ThreadRelation(
            parent_id=main.session_id, kind="subagent", conflicting=True,
        )
        hidden.process.thread_relation = ThreadRelation(parent_id=main.session_id, kind="sidechat")
        other_home = make_snapshot(1).instances[0]
        other_home.instance_id = "OTHER_HOME"
        other_home.sessions[0].process.thread_relation = ThreadRelation(
            parent_id=agent.session_id, kind="subagent",
        )
        snapshot.instances.append(other_home)

        rows = navigation_items(
            snapshot, grouped=False, query="Session", show_hidden=True, collapsed=set(),
        )
        main_row, child_row, *_ = [row for row in rows if row.session_key]
        self.assertEqual(main_row.session_key, main.key)
        self.assertEqual(child_row.session_key, agent.key)
        self.assertIn("└", child_row._content.plain)
        conflicts = [row for row in rows if row.session_key == conflicting.key]
        self.assertEqual(len(conflicts), 1)
        self.assertNotIn("└", conflicts[0]._content.plain)
        self.assertNotIn(hidden.key, [row.session_key for row in rows])
        other_row = next(row for row in rows if row.instance_id == "OTHER_HOME" and row.session_key)
        self.assertNotIn("└", other_row._content.plain)

    async def test_classic_blue_is_the_default_palette(self) -> None:
        snapshot = make_snapshot(1)
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(120, 30)):
            self.assertEqual(app.theme, "codexdeck-blue")
            variables = app.get_css_variables()
            self.assertEqual(variables["background"].upper(), "#0B1120")
            self.assertEqual(variables["surface"].upper(), "#111A2E")
            self.assertEqual(variables["panel"].upper(), "#1B2740")
            self.assertEqual(variables["primary"].upper(), "#60A5FA")
            self.assertEqual(variables["accent"].upper(), "#60A5FA")
            self.assertEqual(variables["border"].upper(), "#263554")
            self.assertEqual(variables["border-blurred"].upper(), "#1C2841")
            self.assertEqual(variables["text-muted"].upper(), "#7C8FA8")
            self.assertEqual(len(app.query("#inspector-header")), 1)

    def test_calm_themes_define_quiet_borders_and_bilingual_labels(self) -> None:
        by_name = {theme.name: theme for theme in CUSTOM_THEMES}
        self.assertEqual(set(by_name), set(THEME_ORDER))
        self.assertEqual(set(THEME_STATE_COLORS), set(THEME_ORDER))
        for name in THEME_ORDER:
            theme = by_name[name]
            self.assertIn("border", theme.variables)
            self.assertIn("border-blurred", theme.variables)
            self.assertNotIn(theme.primary.upper(), {"#BB9AF7", "#FF9E64", "#F5C2E7"})
            self.assertNotEqual(t(f"theme.{name}", "zh"), f"theme.{name}")
            self.assertNotEqual(t(f"theme.{name}", "en"), f"theme.{name}")
        self.assertEqual(
            [value for _, value in SettingsScreen._theme_options("en")],
            list(THEME_ORDER),
        )

    def test_wt_session_truecolor_auto_unlock(self) -> None:
        env: dict[str, str] = {"WT_SESSION": "wt-guid-1"}
        self.assertTrue(ensure_wt_truecolor(use_color=True, environ=env))
        self.assertEqual(env["COLORTERM"], "truecolor")

        respects_no_color = {"WT_SESSION": "wt-guid-1", "NO_COLOR": "1"}
        self.assertFalse(ensure_wt_truecolor(use_color=True, environ=respects_no_color))
        self.assertNotIn("COLORTERM", respects_no_color)

        respects_empty_no_color = {"WT_SESSION": "wt-guid-1", "NO_COLOR": ""}
        self.assertFalse(ensure_wt_truecolor(use_color=True, environ=respects_empty_no_color))
        self.assertNotIn("COLORTERM", respects_empty_no_color)

        respects_existing = {"WT_SESSION": "wt-guid-1", "COLORTERM": "24bit"}
        self.assertFalse(ensure_wt_truecolor(use_color=True, environ=respects_existing))
        self.assertEqual(respects_existing["COLORTERM"], "24bit")

        disabled_color = {"WT_SESSION": "wt-guid-1"}
        self.assertFalse(ensure_wt_truecolor(use_color=False, environ=disabled_color))
        self.assertNotIn("COLORTERM", disabled_color)

        no_wt: dict[str, str] = {}
        self.assertFalse(ensure_wt_truecolor(use_color=True, environ=no_wt))
        self.assertNotIn("COLORTERM", no_wt)

        snapshot = make_snapshot(1)
        with patch.dict("os.environ", {"WT_SESSION": "wt-guid-1"}, clear=True):
            app = CodexDeckApp(FakeEngine(snapshot), snapshot, use_color=True, sampling=False)
            self.assertEqual(app.theme, "codexdeck-blue")
            import os
            self.assertEqual(os.environ.get("COLORTERM"), "truecolor")

    def test_direct_wsl_truecolor_without_windows_terminal_marker(self) -> None:
        for marker in ("WSL_DISTRO_NAME", "WSL_INTEROP"):
            for extra in ({}, {"COLORTERM": ""}):
                env = {"TERM": "xterm-256color", marker: "fixture", **extra}
                with self.subTest(env=env):
                    self.assertTrue(ensure_wt_truecolor(environ=env))
                    self.assertEqual(env["COLORTERM"], "truecolor")
                    self.assertFalse(ensure_wt_truecolor(environ=env))

    def test_wsl_fallback_respects_terminal_and_color_preferences(self) -> None:
        base = {"TERM": "xterm-256color", "WSL_DISTRO_NAME": "Ubuntu"}
        for override in (
            {"TERM": "dumb"}, {"TERM": "linux"}, {"WSL_DISTRO_NAME": ""},
            {"COLORTERM": "other"}, {"NO_COLOR": ""}, {"TMUX": "fixture"},
            {"STY": "fixture"}, {"SSH_TTY": "fixture"}, {"SSH_CONNECTION": "fixture"},
            {"SSH_CLIENT": "fixture"},
        ):
            env = {**base, **override}
            with self.subTest(env=env):
                self.assertFalse(ensure_wt_truecolor(environ=env))
                self.assertEqual(env, {**base, **override})
        self.assertFalse(ensure_wt_truecolor(use_color=False, environ=base))
        self.assertNotIn("COLORTERM", base)

    def test_startup_renderable_has_wide_and_compact_brand_frames(self) -> None:
        wide = render_plain(startup_renderable(0, language="zh"), width=120)
        ready = render_plain(startup_renderable(99, language="zh"), width=120)
        compact = render_plain(startup_renderable(2, compact=True, language="zh"), width=50)
        wide_en = render_plain(startup_renderable(0, language="en"), width=120)
        ready_en = render_plain(startup_renderable(99, language="en"), width=120)

        self.assertIn("██████", wide)
        self.assertIn("██████╗ ███████╗ ██████╗██╗  ██╗", wide)
        self.assertIn("核心", wide)
        self.assertIn("控制台已就绪", ready)
        self.assertIn("CODEXDECK", compact)
        self.assertNotIn("██████", compact)
        self.assertLessEqual(max(map(len, compact.splitlines())), 50)
        self.assertIn("CORE", wide_en)
        self.assertIn("CONSOLE READY", ready_en)
        self.assertEqual(app_startup := CodexDeckApp.STARTUP_DURATION, 0.7)
        self.assertGreater(app_startup, 0.0)

    async def test_startup_overlay_plays_fully_while_initial_sample_prepares(self) -> None:
        snapshot = make_snapshot(1)
        engine = FakeEngine(snapshot)
        empty = MonitorSnapshot("", 2.0, [])
        app = CodexDeckApp(
            engine,
            empty,
            sampling=False,
            startup_animation=True,
            prepare_on_start=True,
        )
        app.STARTUP_FRAME_INTERVAL = 0.01
        app.STARTUP_DURATION = 1.0

        async with app.run_test(size=(120, 30)) as pilot:
            overlay = app.query_one(StartupOverlay)
            self.assertTrue(overlay.display)
            await pilot.pause(0.03)
            self.assertTrue(overlay.display)
            self.assertEqual(engine.baselines, 1)
            self.assertEqual(engine.full_samples, 1)
            self.assertEqual(len(app.snapshot.sessions), 1)
            await pilot.pause(1.05)
            self.assertFalse(overlay.display)
            await pilot.press("3")
            self.assertEqual(app.query_one("#detail-tabs", Tabs).active, "terminal-tab")

    def test_run_tui_defaults_to_animation_and_defers_initial_sample(self) -> None:
        snapshot = make_snapshot(1)
        engine = FakeEngine(snapshot)
        preferences = CodexDeckPreferences()
        module = "codexdeck.presentation.tui.textual_app"

        with (
            patch(f"{module}.load_preferences", return_value=preferences),
            patch(f"{module}.CodexDeckApp") as app_class,
        ):
            app_class.return_value.run.return_value = None
            result = run_textual_tui(engine, True, False)

        self.assertTrue(preferences.startup_animation)
        self.assertEqual(engine.baselines, 0)
        self.assertEqual(result.sessions, ())
        _, initial_snapshot = app_class.call_args.args[:2]
        self.assertEqual(initial_snapshot.sessions, ())
        self.assertTrue(app_class.call_args.kwargs["prepare_on_start"])

    async def test_settings_persists_and_applies_all_preferences(self) -> None:
        snapshot = make_snapshot(1)
        with TemporaryDirectory() as temp:
            preference_file = Path(temp) / "preferences.json"
            app = CodexDeckApp(
                FakeEngine(snapshot),
                snapshot,
                sampling=False,
                preferences=CodexDeckPreferences(startup_animation=False),
                preferences_file=preference_file,
            )

            async with app.run_test(size=(120, 30)) as pilot:
                dark_background = app.query_one("#app-header").styles.background
                await pilot.press("s")
                await pilot.pause()
                self.assertIsInstance(app.screen, SettingsScreen)
                app.screen.query_one("#startup-animation-switch", Switch).value = True
                app.screen.query_one("#group-sessions-switch", Switch).value = False
                app.screen.query_one("#show-hidden-switch", Switch).value = True
                app.screen.query_one("#follow-output-switch", Switch).value = False
                app.screen.query_one("#notifications-switch", Switch).value = False
                app.screen.query_one("#theme-select", Select).value = "textual-light"
                await pilot.pause()

                # Live-apply takes effect and persists before closing the modal.
                self.assertFalse(app.grouped)
                self.assertTrue(app.show_hidden)
                self.assertFalse(app.follow)
                self.assertFalse(app.notifications_enabled)
                self.assertTrue(app.startup_animation_enabled)
                self.assertEqual(app.theme, "textual-light")
                await pilot.press("escape")
                await pilot.pause()
                self.assertEqual(len(app.screen_stack), 1)
                self.assertNotEqual(
                    app.query_one("#app-header").styles.background,
                    dark_background,
                )
                self.assertEqual(app.query_one("#detail-tabs", Tabs).active, "activity-tab")

            self.assertEqual(
                json.loads(preference_file.read_text()),
                {
                    "startup_animation": True,
                    "group_sessions": False,
                    "show_hidden_sessions": True,
                    "follow_output": False,
                    "notifications": False,
                    "theme": "textual-light",
                    "language": "zh",
                },
            )

    async def test_settings_scrolls_cleanly_on_narrow_terminal(self) -> None:
        snapshot = make_snapshot(1)
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(72, 24)) as pilot:
            await pilot.press("s")
            await pilot.pause()

            dialog = app.screen.query_one("#settings-dialog")
            scroll = app.screen.query_one("#settings-scroll")
            self.assertLessEqual(dialog.size.width, 68)
            self.assertGreater(scroll.virtual_size.height, scroll.size.height)
            self.assertEqual(len(app.screen.query(".setting-row")), 7)
            self.assertEqual(len(app.screen.query(Switch)), 5)
            self.assertEqual(len(app.screen.query(Select)), 2)

            for switch in app.screen.query(Switch):
                self.assertLess(switch.region.right, scroll.region.right)

            app.screen.query_one("#theme-select", Select).value = "textual-light"
            await pilot.pause()
            from textual.widgets._select import SelectCurrent

            select_current = app.screen.query_one("#language-select", Select).query_one(SelectCurrent)
            self.assertNotEqual(select_current.styles.background.ansi, -1)
            self.assertGreater(select_current.styles.background.a, 0)

            scroll.scroll_end(animate=False)
            await pilot.pause()
            self.assertGreater(scroll.scroll_y, 0)
            self.assertTrue(app.screen.query_one("#theme-select", Select).display)

        minimum = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)
        async with minimum.run_test(size=(50, 20)) as pilot:
            await pilot.press("s")
            await pilot.pause()
            dialog = minimum.screen.query_one("#settings-dialog")
            scroll = minimum.screen.query_one("#settings-scroll")
            hint = minimum.screen.query_one("#settings-actions", Static)
            self.assertLessEqual(dialog.size.width, 48)
            self.assertGreater(scroll.size.height, 0)
            self.assertGreater(scroll.virtual_size.height, scroll.size.height)
            self.assertIn("Esc / q", str(hint.render()))
            status = minimum.screen.query_one("#settings-save-state", Static)
            self.assertIn("实时生效", str(status.render()))
            first_switch = minimum.screen.query_one("#startup-animation-switch", Switch)
            first_switch.focus()
            label = first_switch.parent.query_one(".switch-state", Static)  # type: ignore[union-attr]
            self.assertEqual(str(label.render()), "关")
            await pilot.press("space")
            await pilot.pause()
            self.assertEqual(str(label.render()), "开")
            self.assertTrue(minimum.startup_animation_enabled)

    async def test_settings_live_apply_preserves_flat_override_and_closes_on_q(self) -> None:
        snapshot = make_snapshot(1)
        app = CodexDeckApp(
            FakeEngine(snapshot),
            snapshot,
            flat=True,
            sampling=False,
            preferences=CodexDeckPreferences(startup_animation=False, group_sessions=True),
        )

        async with app.run_test(size=(120, 30)) as pilot:
            self.assertFalse(app.grouped)
            await pilot.press("s")
            await pilot.pause()
            app.screen.query_one("#show-hidden-switch", Switch).value = True
            await pilot.pause()
            self.assertTrue(app.show_hidden)
            self.assertFalse(app.grouped)
            await pilot.press("q")
            await pilot.pause()
            self.assertEqual(len(app.screen_stack), 1)
            self.assertFalse(app.grouped)

    async def test_overview_prioritizes_action_required_and_anomaly_key_selects_it(self) -> None:
        snapshot = make_snapshot(2)
        waiting = snapshot.sessions[1]
        waiting.attention = AttentionState.APPROVAL
        waiting.attention_request = AttentionRequest(
            AttentionState.APPROVAL,
            call_id="call-1",
            summary="等待用户操作",
            detail="Approve command",
            started_at=10.0,
        )
        waiting.current_operation = CurrentOperationSummary(
            "attention", "等待用户操作", "Approve command", 10.0
        )
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            sessions = [item for item in app.query(NavigationItem) if item.kind == "session"]
            self.assertEqual(sessions[0].session_key, waiting.key)
            self.assertIn(
                "[需操作] Approv",
                str(sessions[0].query_one(Static).render()),
            )
            self.assertIn("待处理 1", str(app.query_one("#app-header").render()))
            app.selected_session = snapshot.sessions[0]
            await pilot.press("]")
            self.assertIs(app.selected_session, waiting)
            self.assertEqual(app.query_one("#detail-tabs", Tabs).active, "activity-tab")
            selected = app.selected_session
            await pilot.press("tab")
            self.assertIs(app.selected_session, selected)
            self.assertIsNot(app.focused, app.query_one("#session-list", ListView))

    async def test_attention_transition_notifications_follow_preference(self) -> None:
        snapshot = make_snapshot(1)
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)
        notices: list[tuple[str, dict[str, object]]] = []

        async with app.run_test(size=(120, 24)) as pilot:
            app.notifications_enabled = True
            app.notify = lambda message, **kwargs: notices.append((message, kwargs))  # type: ignore[method-assign]
            refreshed = make_snapshot(1)
            session = refreshed.sessions[0]
            session.attention = AttentionState.USER_INPUT
            session.attention_request = AttentionRequest(
                AttentionState.USER_INPUT,
                summary="等待用户操作",
                detail="Choose an option",
            )
            app._apply_snapshot(refreshed)
            await pilot.pause()
            self.assertEqual(notices[0][0], "Choose an option")
            self.assertIn("等待你操作", str(notices[0][1]["title"]))

            app.notifications_enabled = False
            resolved = make_snapshot(1)
            app._apply_snapshot(resolved)
            suppressed = make_snapshot(1)
            suppressed.sessions[0].attention_request = AttentionRequest(
                AttentionState.USER_INPUT,
                summary="等待用户操作",
                detail="Choose another option",
            )
            app._apply_snapshot(suppressed)
            await pilot.pause()
            self.assertEqual(len(notices), 1)

    def test_unparsed_trace_hides_internal_identity_and_raw_object(self) -> None:
        line = _timeline_line(
            NormalizedEvent(
                10.0,
                "UNPARSED_PAYLOAD",
                "未识别协议数据",
                "event_msg:future · 80 chars · abcdef1234",
                unparsed=UnparsedPayload(
                    "event_msg:future",
                    80,
                    "abcdef1234567890",
                    '{"token":"[REDACTED]"}',
                ),
            )
        )

        self.assertIn("提示", render_plain(line))
        self.assertNotIn("event_msg:future", render_plain(line))
        self.assertNotIn("abcdef1234", render_plain(line))
        self.assertNotIn("REDACTED", render_plain(line))

    def test_plan_trace_visualizes_step_state(self) -> None:
        line = _timeline_line(
            NormalizedEvent(
                10.0,
                "PLAN_UPDATED",
                "计划已更新",
                metadata={
                    "plan": [
                        {"step": "解析 rollout 增量", "status": "completed"},
                        {"step": "刷新 Activity", "status": "in_progress"},
                    ]
                },
            )
        )

        self.assertIn("✓ 解析 rollout 增量", render_plain(line))
        self.assertIn("解析 rollout 增量", render_plain(line))
        self.assertIn("→ 刷新 Activity", render_plain(line))
        self.assertNotIn("{'step'", render_plain(line))

    def test_manual_compact_trace_shows_context_evidence(self) -> None:
        line = _timeline_line(
            NormalizedEvent(
                10.0,
                "COMPACTING",
                "正在压缩上下文",
                "检测到手动 compact 任务",
                metadata={
                    "trigger": "manual",
                    "context_tokens": 216_402,
                    "context_window": 353_400,
                    "auto_compact_token_limit": 220_000,
                },
            )
        )

        self.assertIn("压缩", render_plain(line))
        self.assertIn("COMPACT", render_plain(_timeline_line(
            NormalizedEvent(
                10.0,
                "COMPACTING",
                "正在压缩上下文",
                "检测到手动 compact 任务",
                metadata={"trigger": "manual"},
            ),
            language="en",
        )))
        self.assertIn("手动 compact", render_plain(line))
        self.assertIn("216,402 / 353,400", render_plain(line))
        self.assertIn("61.2%", render_plain(line))
        self.assertIn("216,402 / 220,000", render_plain(line))
        self.assertIn("98.4%", render_plain(line))
        self.assertIn("剩余 3,598", render_plain(line))

    def test_diagnosis_keeps_conclusion_and_hides_repeated_capacity(self) -> None:
        snapshot = make_snapshot(1)
        instance = snapshot.instances[0]
        instance.auto_compact_token_limit = 220_000
        instance.auto_compact_config_source = "config.toml"
        session = instance.sessions[0]
        session.token_usage = TokenUsageSummary(
            context_tokens=216_402,
            context_window=353_400,
        )

        output = io.StringIO()
        console = Console(width=120, file=output, color_system=None)
        session.diagnosis = [DiagnosisFinding("info", "模型正在生成", "正常进展")]
        console.print(_diagnosis_renderable(session, instance))
        rendered = output.getvalue()

        self.assertIn("诊断结论", rendered)
        self.assertIn("证据属性  推导", rendered)
        self.assertIn("置信度 中", rendered)
        self.assertIn("完整度 完整", rendered)
        self.assertIn("数据质量", rendered)
        self.assertIn("源终端定位", rendered)
        self.assertIn("定位线索不足", rendered)
        self.assertIn("PID", rendered)
        self.assertNotIn("自动 compact 边界", rendered)
        self.assertNotIn("config.toml", rendered)
        self.assertNotIn("历史趋势", rendered)
        self.assertNotIn("15m", rendered)
        self.assertNotIn("p50", rendered)
        detail_count, _ = _diagnosis_details_renderable(session, instance)
        self.assertEqual(detail_count, 0)

    def test_diagnosis_details_show_full_redacted_unknown_payload(self) -> None:
        snapshot = make_snapshot(1)
        session = snapshot.sessions[0]
        full_payload = '{"detail":"' + "x" * 400 + '","token":"[REDACTED]"}'
        session.events = [
            NormalizedEvent(
                10.0,
                "UNPARSED_PAYLOAD",
                "event_msg:future_protocol_event",
                source="rollout",
                source_id="rollout:42",
                complete=False,
                metadata={"diagnostic_payload": full_payload},
                unparsed=UnparsedPayload(
                    "event_msg:future_protocol_event",
                    len(full_payload),
                    "a" * 64,
                    full_payload[:240],
                    True,
                ),
            )
        ]

        count, details = _diagnosis_details_renderable(session, snapshot.instances[0])
        rendered = render_plain(details, width=160)

        self.assertEqual(count, 1)
        self.assertIn("完整脱敏 payload", rendered)
        self.assertIn("x" * 300, "".join(rendered.splitlines()))
        self.assertIn("[REDACTED]", rendered)

    def test_diagnosis_details_show_ingress_backlog_and_gap(self) -> None:
        snapshot = make_snapshot(1)
        instance = snapshot.instances[0]
        session = instance.sessions[0]
        session.process.rollout_path = "/workspace-a/rollout.jsonl"
        instance.rollout_activity = [
            {
                "path": session.process.rollout_path,
                "backlog_bytes": 4096,
                "backlog_records_lower_bound": 2,
                "backlog_age_seconds": 1.5,
                "budget_exceeded": True,
                "gap_count": 1,
                "skipped_bytes": 300000,
                "gap_reason": "oversize_jsonl_record",
            }
        ]

        count, details = _diagnosis_details_renderable(session, instance)
        rendered = render_plain(details)

        self.assertGreater(count, 0)
        self.assertIn("Rollout 入口", rendered)
        self.assertIn("积压记录下界  2", rendered)
        self.assertIn("oversize_jsonl_record", rendered)

    def test_diagnosis_details_label_truncated_unknown_payload(self) -> None:
        snapshot = make_snapshot(1)
        session = snapshot.sessions[0]
        session.events = [
            NormalizedEvent(
                10.0,
                "UNPARSED_PAYLOAD",
                "event_msg:future_protocol_event",
                metadata={
                    "diagnostic_payload": '{"detail":"retained"}',
                    "diagnostic_payload_dropped_chars": 5904,
                },
                unparsed=UnparsedPayload(
                    "event_msg:future_protocol_event", 10_000, "a" * 64, "preview", True
                ),
            )
        ]

        _, details = _diagnosis_details_renderable(session, snapshot.instances[0])
        rendered = render_plain(details, width=160)
        self.assertIn("已截断，省略 5904 chars", rendered)
        self.assertIn("retained", rendered)

    def test_derived_tool_boundaries_are_not_protocol_anomalies(self) -> None:
        snapshot = make_snapshot(1)
        session = snapshot.sessions[0]
        session.events = [
            NormalizedEvent(
                10.0,
                "TOOL_RUNNING",
                "exec_command",
                source="rollout",
                source_id="tool-start",
                derived=True,
                complete=False,
            ),
            NormalizedEvent(
                11.0,
                "TOOL_COMPLETED",
                "exec_command",
                source="rollout",
                source_id="tool-complete",
                derived=True,
                complete=False,
            ),
        ]

        summary = render_plain(_diagnosis_renderable(session, snapshot.instances[0]))
        detail_count, _ = _diagnosis_details_renderable(session, snapshot.instances[0])

        self.assertNotIn("不完整协议事件", summary)
        self.assertEqual(detail_count, 0)

    def test_user_notice_hides_internal_completeness_and_explains_actual_delay(self) -> None:
        snapshot = make_snapshot(1)
        session = snapshot.sessions[0]
        session.completeness = SessionCompleteness(
            lifecycle=AxisCompleteness("lifecycle", complete=False),
        )
        self.assertEqual(user_notice(session), "")
        session.observation = replace(session.observation, collector_stale=True)
        self.assertIn("监测异常", user_notice(session))
        self.assertNotIn("证据", user_notice(session))

    async def test_concise_action_notice_clears_after_progress_without_audit_details(self) -> None:
        snapshot = make_snapshot(1)
        snapshot.sessions[0].attention_request = AttentionRequest(AttentionState.APPROVAL)
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            notice = app.query_one("#session-notice", Static)
            self.assertTrue(notice.display)
            self.assertIn("回到 Codex", str(notice.render()))
            app._apply_snapshot(make_snapshot(1))
            await pilot.pause()
            self.assertFalse(notice.display)
            self.assertEqual(len(app.query("#diagnosis-panel")), 0)

    def test_user_notice_reports_failure_and_connection_stall_in_plain_language(self) -> None:
        session = make_snapshot(1).sessions[0]
        session.current_failure = FailureInfo("api", "internal failure detail")
        self.assertIn("查看并重试", user_notice(session))
        self.assertNotIn("internal failure detail", user_notice(session))
        session.current_failure = None
        session.network = NetworkEvidence(NetworkState.STALLED)
        self.assertIn("检查网络", user_notice(session))

    async def test_regular_user_view_has_no_diagnosis_audit_page(self) -> None:
        snapshot = make_snapshot(1)
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            self.assertEqual(len(app.query("#diagnosis-panel")), 0)
            self.assertEqual(len(app.query("#diagnosis-details")), 0)
            await pilot.press("2")
            self.assertEqual(app.query_one("#detail-tabs", Tabs).active, "terminal-tab")
            self.assertEqual(len(app.query_one("#detail-tabs", Tabs).query("Tab")), 2)
            await pilot.press("1", "3")
            self.assertEqual(app.query_one("#detail-tabs", Tabs).active, "terminal-tab")
            await pilot.press("1")
            self.assertEqual(app.query_one("#detail-tabs", Tabs).active, "activity-tab")

    def test_timeline_restores_trimmed_compact_from_summary(self) -> None:
        session = make_snapshot(1).sessions[0]
        session.events = []
        session.compactions = [
            CompactionSummary(
                started_at=10.0,
                completed_at=70.0,
                trigger="manual",
                context_tokens=216_402,
                context_window=353_400,
                turn_id="compact-turn",
            )
        ]

        entries = timeline_entries(session)

        self.assertEqual(
            [entry["kind"] for entry in entries],
            ["COMPACTING", "COMPACT_COMPLETED"],
        )

    def test_active_compact_edges_remain_visible_until_success_terminal(self) -> None:
        session = make_snapshot(1).sessions[0]
        session.events = [
            NormalizedEvent(10, "COMPACT_REQUESTED", "requested", turn_id="turn"),
            NormalizedEvent(11, "COMPACTING", "running", turn_id="turn"),
        ]
        session.compactions = [
            CompactionSummary(
                operation_id="operation",
                status="running",
                requested_at=10,
                started_at=11,
                trigger="manual",
                turn_id="turn",
            )
        ]
        self.assertEqual(
            [entry.kind for entry in timeline_entries(session)],
            ["COMPACT_REQUESTED", "COMPACTING"],
        )

        session.events.append(NormalizedEvent(12, "COMPACT_FAILED", "failed", turn_id="turn"))
        session.compactions[0] = CompactionSummary(
            operation_id="operation",
            status="failed",
            requested_at=10,
            started_at=11,
            failed_at=12,
            trigger="manual",
            turn_id="turn",
        )
        self.assertEqual(
            [entry.kind for entry in timeline_entries(session)],
            ["COMPACT_REQUESTED", "COMPACTING", "COMPACT_FAILED"],
        )

    def test_tool_output_hides_serialized_and_summarizes_background_wait(self) -> None:
        line = _timeline_line(
            NormalizedEvent(
                10.0,
                "TOOL_COMPLETED",
                "工具完成",
                metadata={
                    "arguments": '{"query":"session events","count":2}',
                    "output": '{"status":"completed","result":"two matching sessions"}',
                },
            ),
        )
        rendered = render_plain(line)
        self.assertNotIn("session events", rendered)
        self.assertNotIn("two matching sessions", rendered)
        self.assertNotIn('{"status"', rendered)

        background = _timeline_line(
            NormalizedEvent(
                11.0,
                "TOOL_COMPLETED",
                "工具已返回",
                metadata={
                    "background_running": True,
                    "background_cell_id": "199",
                    "background_wait_seconds": 10.0,
                    "background_output_empty": True,
                    "output": "",
                },
            ),
        )
        background_rendered = render_plain(background)
        self.assertIn("后台", background_rendered)
        self.assertIn("cell 199 · 已等待 10.0s · 暂无新输出", background_rendered)
        self.assertNotIn("Wall time", background_rendered)
        self.assertNotIn("Output:", background_rendered)
        self.assertIn("TASK", render_plain(_timeline_line(
            NormalizedEvent(
                11.0,
                "TOOL_COMPLETED",
                "工具已返回",
                metadata={
                    "background_running": True,
                    "background_cell_id": "199",
                    "background_wait_seconds": 10.0,
                    "background_output_empty": True,
                },
            ),
            language="en",
        )))

    def test_activity_shows_retry_attempt_and_structured_error_message(self) -> None:
        retry = NormalizedEvent(
            10.0,
            "RECONNECTING",
            "响应流正在重连",
            'run_turn{thread_id="THREAD"}: stream disconnected - retrying sampling request '
            '(2/5 in 1s)... {"transport":"websocket"}',
        )
        failure = NormalizedEvent(
            11.0,
            "TURN_FAILED",
            "Turn 失败",
            'HTTP 503: {"error":{"message":"上游服务暂不可用","code":"server_error"}}',
        )
        for event, expected in ((retry, "重试 2/5"), (failure, "上游服务暂不可用")):
            with self.subTest(event=event.kind):
                rendered = render_plain(_timeline_line(event))
                self.assertIn(expected, rendered)
                self.assertNotIn("{", rendered)
                self.assertNotIn("THREAD", rendered)
                self.assertNotIn("server_error", rendered)

    def test_activity_displays_capacity_message_from_error_envelopes(self) -> None:
        message = "The selected model is at capacity. Please try a different model."
        payload = json.dumps({"error": {"message": message, "code": "capacity"}})
        for detail in (
            f"HTTP 503: {json.dumps({'response': {'body': payload}})}",
            f"SSE event: {{\"response\":{{\"error\":{{\"message\":{json.dumps(message)},…",
            f"```json\n{payload}\n```",
        ):
            with self.subTest(detail=detail):
                rendered = render_plain(
                    _timeline_line(NormalizedEvent(10.0, "TURN_FAILED", "模型调用失败", detail))
                )
                self.assertIn(message, rendered)
                self.assertNotIn("{", rendered)
                self.assertNotIn("HTTP 503", rendered)
                self.assertNotIn("SSE event", rendered)

        retry = NormalizedEvent(
            11.0,
            "RECONNECTING",
            "响应流正在重连",
            "stream disconnected - retrying sampling request (2/5 in 1s)...",
            failure=FailureInfo("capacity", "正在重连", payload),
        )
        rendered = render_plain(_timeline_line(retry))
        self.assertIn("重试 2/5", rendered)
        self.assertIn(message, rendered)
        self.assertNotIn("{", rendered)

        real_retry = (
            'handle_response_stream_error{request=Sampling}: '
            'stream disconnected - retrying sampling request (1/5 in 347.995385398s)... '
            'turn_id=TURN_ID retries=1 max_retries=5 '
            'sampling_error=Selected model is at capacity. Please try a different model.'
        )
        rendered = render_plain(
            _timeline_line(NormalizedEvent(12.0, "RECONNECTING", "响应流正在重连", real_retry))
        )
        self.assertIn("重试 1/5", rendered)
        self.assertIn("Selected model is at capacity. Please try a different model.", rendered)
        self.assertNotIn("{", rendered)

        tracing_only = (
            'session_loop{thread_id=THREAD}:submission_dispatch{otel.name="op.dispatch.turn_input"}'
        )
        rendered = render_plain(
            _timeline_line(
                NormalizedEvent(13.0, "EVENT", "响应流正在重连", tracing_only)
            )
        )
        self.assertNotIn("session_loop", rendered)
        self.assertNotIn("thread_id", rendered)
        raw_retry = replace(retry, detail=f"{retry.detail} {payload}", failure=None)
        self.assertIn(message, render_plain(_timeline_line(raw_retry)))

    def test_retry_reason_metadata_survives_long_log_prefix(self) -> None:
        event = NormalizedEvent(
            10.0,
            "RECONNECTING",
            "响应流正在重连",
            "long tracing prefix",
            metadata={"retry_reason": "Selected model is at capacity. Please try a different model."},
        )
        rendered = render_plain(_timeline_line(event))
        self.assertIn("Selected model is at capacity. Please try a different model.", rendered)
        self.assertNotIn("long tracing prefix", rendered)

    def test_tool_orchestration_source_is_replaced_by_call_summary(self) -> None:
        script = (
            'const result = await tools.exec_command({"cmd":"uv run tests"});\ntext(result.output);'
        )
        line = _timeline_line(
            NormalizedEvent(
                10.0,
                "TOOL_RUNNING",
                "工具正在运行",
                metadata={
                    "command": "uv run tests",
                    "arguments": script,
                    "nested_tools": ["exec_command"],
                },
            )
        )

        self.assertIn("调用", render_plain(line))
        self.assertIn("exec_command", render_plain(line))
        self.assertNotIn("const result", render_plain(line))
        self.assertNotIn("await tools", render_plain(line))
        self.assertIn("CALLS", render_plain(_timeline_line(
            NormalizedEvent(
                10.0,
                "TOOL_RUNNING",
                "工具正在运行",
                metadata={"command": "uv run tests", "nested_tools": ["exec_command"]},
            ),
            language="en",
        )))

    def test_activity_filters_noise_and_tool_output(self) -> None:
        session = make_snapshot(1).sessions[0]
        session.events = [
            NormalizedEvent(1.0, "REASONING_SUMMARY", "推理摘要"),
            NormalizedEvent(2.0, "MODEL_PROGRESS", "模型进度"),
            NormalizedEvent(3.0, "TOOL_COMPLETED", "工具完成"),
        ]
        self.assertEqual(
            [_kind(item) for item in timeline_entries(session)],
            ["TOOL_COMPLETED"],
        )
        line = _timeline_line(
            NormalizedEvent(
                3.0,
                "TOOL_COMPLETED",
                "工具完成",
                metadata={"output": '{"message":"hidden output"}'},
            ),
        )
        self.assertNotIn("hidden output", render_plain(line))

    def test_activity_folds_completed_tool_boundaries(self) -> None:
        session = make_snapshot(1).sessions[0]
        session.events = [
            NormalizedEvent(
                1.0,
                "TOOL_RUNNING",
                "工具正在运行",
                source_id="start",
                metadata={
                    "call_id": "call-1",
                    "display_name": "Shell 命令",
                    "tool_name": "exec_command",
                    "command": "uv run tests",
                },
            ),
            NormalizedEvent(
                3.0,
                "TOOL_COMPLETED",
                "工具已返回",
                source_id="done",
                metadata={
                    "call_id": "call-1",
                    "display_name": "custom_tool_call_output",
                    "display_name_is_fallback": True,
                },
            ),
        ]

        operational = timeline_entries(session)

        self.assertEqual([_kind(item) for item in operational], ["TOOL_COMPLETED"])
        self.assertEqual(operational[0].metadata["duration_seconds"], 2.0)
        self.assertEqual(operational[0].metadata["display_name"], "Shell 命令")
        self.assertEqual(operational[0].metadata["tool_name"], "exec_command")
        rendered = render_plain(_timeline_line(operational[0]))
        self.assertIn("Shell 命令 调用完成", rendered)
        self.assertIn("工具", rendered)
        self.assertIn("exec_command", rendered)
        self.assertNotIn("custom_tool_call_output", rendered)
        self.assertIn("TOOL", render_plain(_timeline_line(operational[0], language="en")))

    def test_execution_trace_renders_command_and_pending_file(self) -> None:
        line = _timeline_line(
            NormalizedEvent(
                10.0,
                "TOOL_RUNNING",
                "工具正在运行",
                "exec",
                metadata={
                    "display_name": "exec",
                    "command": "uv run tests",
                    "cwd": "/workspace/project",
                    "files": ["/workspace/project/src/app.py"],
                },
            )
        )

        self.assertIn("写入", render_plain(line))
        self.assertIn("$ uv run tests", render_plain(line))
        self.assertIn("PENDING  /workspace/project/src/app.py", render_plain(line))
        en_rendered = render_plain(_timeline_line(
            NormalizedEvent(
                10.0,
                "TOOL_RUNNING",
                "工具正在运行",
                "exec",
                metadata={
                    "display_name": "exec",
                    "command": "uv run tests",
                    "cwd": "/workspace/project",
                    "files": ["/workspace/project/src/app.py"],
                },
            ),
            language="en",
        ))
        self.assertIn("WRITE", en_rendered)
        self.assertIn("FILE", en_rendered)

    def test_live_poll_uses_fast_event_refresh_between_full_samples(self) -> None:
        snapshot = make_snapshot(1)
        engine = FakeEngine(snapshot)
        app = CodexDeckApp(engine, snapshot, sampling=False)
        samples: list[bool] = []
        app._start_sample = lambda *, full: samples.append(full)  # type: ignore[method-assign]

        app.sampling = True
        app._poll_live_events()

        self.assertEqual(samples, [False])
        self.assertEqual(engine.full_samples, 0)
        self.assertEqual(engine.event_samples, 0)

    async def test_clock_tick_updates_ages_without_rebuilding_widgets_or_logs(self) -> None:
        snapshot = make_snapshot(1)
        snapshot.sessions[0].events = [NormalizedEvent(10, "MODEL_PROGRESS", "progress")]
        engine = FakeEngine(snapshot)
        app = CodexDeckApp(engine, snapshot, sampling=False)

        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            navigation = list(app.query(NavigationItem))
            log = app.query_one("#activity-panel", RichLog)
            line_count = len(log.lines)
            await app._clock_tick()
            await pilot.pause()
            self.assertEqual(
                [id(item) for item in app.query(NavigationItem)], [id(item) for item in navigation]
            )
            self.assertEqual(len(log.lines), line_count)
            self.assertEqual(engine.full_samples, 0)
            self.assertEqual(engine.event_samples, 0)
            inspector = app.query_one(SessionInspector)
            with (
                patch.object(inspector, "show_session", wraps=inspector.show_session) as show,
                patch.object(log, "clear", wraps=log.clear) as clear,
                patch.object(log, "write", wraps=log.write) as write,
            ):
                await app._clock_tick()
                await pilot.pause()

            show.assert_not_called()
            clear.assert_not_called()
            write.assert_not_called()

    async def test_navigation_rebuild_handles_unmounted_and_concurrent_requests(self) -> None:
        snapshot = make_snapshot(1)
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(120, 30)):
            with patch.object(app, "query_one", side_effect=NoMatches("screen is unmounted")):
                await app._rebuild_navigation()

            self.assertFalse(app.rebuilding)
            app.rebuilding = True
            await app._rebuild_navigation()
            self.assertTrue(app.navigation_dirty)

    async def test_unchanged_fast_samples_do_not_update_widgets(self) -> None:
        snapshot = make_snapshot(1)
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(72, 24)) as pilot:
            await pilot.pause()
            inspector = app.query_one(SessionInspector)
            status = app.query_one("#status-line", Static)
            with (
                patch.object(inspector, "show_session", wraps=inspector.show_session) as show,
                patch.object(status, "update", wraps=status.update) as update,
            ):
                for _ in range(100):
                    app._finish_sample(snapshot, "")
                await pilot.pause()

            show.assert_not_called()
            update.assert_not_called()

    async def test_wide_layout_header_and_inspector_refresh(self) -> None:
        snapshot = make_snapshot()
        snapshot.generated_at = "2000-01-01T03:04:05+00:00"
        engine = FakeEngine(snapshot)
        app = CodexDeckApp(engine, snapshot, sampling=False)

        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            self.assertEqual(len(app.query(NavigationItem)), 4)
            title = str(app.query_one("#session-title", Static).render())
            self.assertIn("Session 0", title)
            self.assertEqual(engine.pinned, snapshot.sessions[0])
            self.assertFalse(app.screen.has_class("compact"))
            header = str(app.query_one("#app-header", Static).render())
            self.assertIn("会话 3", header)
            self.assertIn("已隐藏 0", header)
            self.assertIn("异常 0", header)
            self.assertNotIn("03:04:05", header)
            self.assertNotIn("SAMPLE", header)

            refreshed = make_snapshot(1)
            refreshed.sessions[0].process.session_title = "Refreshed session"
            app._apply_snapshot(refreshed)
            await pilot.pause()
            self.assertEqual(len(app.query(NavigationItem)), 2)
            self.assertIn(
                "Refreshed session",
                str(app.query_one("#session-title", Static).render()),
            )

    async def test_inspector_header_exposes_incomplete_state_axes(self) -> None:
        snapshot = make_snapshot(1)
        snapshot.sessions[0].completeness = SessionCompleteness(
            lifecycle=AxisCompleteness("lifecycle", complete=False),
            attention=AxisCompleteness("attention", complete=False),
        )
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            health = str(app.query_one("#health-strip", Static).render())
            self.assertNotIn("证据不完整", health)
            self.assertNotIn("lifecycle", health)

    async def test_navigation_hides_exited_and_confirmed_background_sessions(self) -> None:
        snapshot = make_snapshot(3)
        foreground, background, exited = snapshot.sessions
        foreground.process.process_group_id = 1000
        foreground.process.foreground_process_group_id = 1000
        foreground.process.terminal = "pts/1"
        background.process.process_group_id = 1001
        background.process.foreground_process_group_id = 2001
        background.process.terminal = "pts/2"
        exited.process_exited = True
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            rows = [item for item in app.query(NavigationItem) if item.kind == "session"]
            header = str(app.query_one("#app-header", Static).render())

            self.assertEqual([item.session_key for item in rows], [foreground.key])
            self.assertEqual(app.selected_session.key, foreground.key)
            self.assertIn("会话 1", header)
            self.assertIn("已隐藏 2", header)
            self.assertIn("仅显示活跃会话", header)

            await pilot.press("h")
            await pilot.pause()
            rows = [item for item in app.query(NavigationItem) if item.kind == "session"]
            rendered_rows = [str(item.query_one(Static).render()) for item in rows]
            header = str(app.query_one("#app-header", Static).render())

            self.assertEqual(len(rows), 3)
            self.assertEqual(rows[0].session_key, foreground.key)
            self.assertTrue(any("后台运行" in row for row in rendered_rows))
            self.assertTrue(any("已退出" in row for row in rendered_rows))
            self.assertIn("显示全部", header)

            hidden_row = next(item for item in rows if item.session_key == background.key)
            app.query_one("#session-list", ListView).index = list(
                app.query_one("#session-list", ListView).children
            ).index(hidden_row)
            app._select_item(hidden_row)
            self.assertEqual(app.selected_session.key, background.key)

            await pilot.press("h")
            await pilot.pause()
            rows = [item for item in app.query(NavigationItem) if item.kind == "session"]
            self.assertEqual([item.session_key for item in rows], [foreground.key])
            self.assertEqual(app.selected_session.key, foreground.key)

    async def test_exited_parent_does_not_reappear_above_live_agent(self) -> None:
        snapshot = make_snapshot(3)
        parent, child, grandchild = snapshot.sessions
        child.process.thread_relation = ThreadRelation(parent_id=parent.session_id, kind="subagent")
        grandchild.process.thread_relation = ThreadRelation(
            parent_id=child.session_id, kind="subagent",
        )
        grandchild.attention_request = AttentionRequest(AttentionState.APPROVAL)
        grandchild.attention = AttentionState.APPROVAL
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            parent.process_exited = True
            app._apply_snapshot(snapshot)
            await pilot.pause()
            rows = [item for item in app.query(NavigationItem) if item.kind == "session"]
            self.assertEqual([item.session_key for item in rows], [child.key])

            await pilot.press("]")
            self.assertIs(app.selected_session, grandchild)
            rows = [item for item in app.query(NavigationItem) if item.kind == "session"]
            self.assertEqual([item.session_key for item in rows], [child.key, grandchild.key])

            await pilot.press("h")
            rows = [item for item in app.query(NavigationItem) if item.kind == "session"]
            self.assertIn(parent.key, [item.session_key for item in rows])

    async def test_refresh_preserves_log_scroll_focus_and_navigation_widgets(self) -> None:
        snapshot = make_snapshot(1)
        snapshot.sessions[0].events = [
            NormalizedEvent(float(index), "WARNING", f"Event {index}", "detail")
            for index in range(80)
        ]
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(120, 24)) as pilot:
            await pilot.pause()
            log = app.query_one("#activity-panel", RichLog)
            log.focus()
            log.scroll_to(y=8, animate=False, immediate=True)
            await pilot.pause()
            self.assertFalse(log.is_vertical_scroll_end)
            previous_scroll_y = log.scroll_y
            previous_navigation = tuple(app.query(NavigationItem))

            refreshed = make_snapshot(1)
            refreshed.sessions[0].events = [
                NormalizedEvent(float(index), "WARNING", f"Event {index}", "detail")
                for index in range(81)
            ]
            app._apply_snapshot(refreshed)
            await pilot.pause()

            self.assertEqual(log.scroll_y, previous_scroll_y)
            self.assertIs(app.focused, log)
            self.assertEqual(tuple(app.query(NavigationItem)), previous_navigation)
            self.assertFalse(log.is_vertical_scroll_end)

            await pilot.resize_terminal(100, 24)
            await pilot.pause(0.1)
            self.assertEqual(log.scroll_x, 0)
            self.assertEqual(log.scroll_y, previous_scroll_y)
            self.assertFalse(log.show_horizontal_scrollbar)
            self.assertFalse(log.is_vertical_scroll_end)

            log.scroll_end(animate=False, immediate=True, x_axis=False)
            await pilot.pause()
            self.assertTrue(log.is_vertical_scroll_end)
            await pilot.resize_terminal(96, 24)
            await pilot.pause(0.1)
            self.assertEqual(log.scroll_x, 0)
            self.assertTrue(log.is_vertical_scroll_end)

    async def test_activity_reflows_after_hidden_update_and_resize(self) -> None:
        snapshot = make_snapshot(1)
        snapshot.sessions[0].events = [
            NormalizedEvent(
                float(index),
                "WARNING",
                f"Visible activity event {index}",
                "detail remains readable after layout changes",
            )
            for index in range(20)
        ]
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            log = app.query_one("#activity-panel", RichLog)

            await pilot.press("2")
            await pilot.pause()
            refreshed = make_snapshot(1)
            refreshed.sessions[0].events = [
                *snapshot.sessions[0].events,
                NormalizedEvent(
                    21.0,
                    "WARNING",
                    "Visible activity event 21",
                    "latest hidden-tab update",
                ),
            ]
            app._apply_snapshot(refreshed)
            await pilot.pause()

            await pilot.press("1")
            await pilot.pause()
            visible = "\n".join(log.render_line(row).text for row in range(log.size.height))
            self.assertIn("Visible activity event 21", visible)

            await pilot.resize_terminal(50, 20)
            await pilot.pause(0.1)
            await pilot.resize_terminal(120, 30)
            await pilot.pause(0.1)
            visible = "\n".join(log.render_line(row).text for row in range(log.size.height))
            self.assertIn("事件", visible)
            self.assertIn("Visible activity event 21", visible)
            self.assertNotEqual(
                {line.strip() for line in visible.splitlines() if line.strip()},
                {"..."},
            )

    async def test_session_row_and_health_refresh_in_place(self) -> None:
        snapshot = make_snapshot(1)
        session = snapshot.sessions[0]
        session.lifecycle = LifecycleState.WAITING_RESPONSE
        session.phase = "请求已发送"
        session.alert = "PRE_REQUEST_STALL"
        session.alert_level = "警告"
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(120, 24)) as pilot:
            await pilot.pause()
            row = next(item for item in app.query(NavigationItem) if item.kind == "session")
            runtime = app.query_one("#health-strip", Static)
            previous_navigation = tuple(app.query(NavigationItem))
            self.assertIn("请求已发送", str(row.query_one(Static).render()))
            self.assertIn("gpt-test", str(runtime.render()))
            self.assertEqual(session_marker(session)[0], "△")

            refreshed = make_snapshot(1)
            refreshed_session = refreshed.sessions[0]
            refreshed_session.lifecycle = LifecycleState.GENERATING
            refreshed_session.phase = "模型正在生成"
            refreshed_session.process.model = "gpt-refreshed"
            app._apply_snapshot(refreshed)
            await pilot.pause()

            self.assertIn("模型正在生成", str(row.query_one(Static).render()))
            self.assertNotIn("等待警告", str(row.query_one(Static).render()))
            self.assertIn("gpt-refreshed", str(runtime.render()))
            self.assertEqual(tuple(app.query(NavigationItem)), previous_navigation)

    async def test_session_row_shows_readable_status_details(self) -> None:
        snapshot = make_snapshot(2)
        reconnecting, failed = snapshot.sessions
        reconnecting.recovery = RecoveryState.RECONNECTING
        reconnecting.current_operation = CurrentOperationSummary(
            "recovery",
            "响应流正在重连",
            'stream disconnected - retrying sampling request (1/4 in 1s)... {"id":"CALL"}',
        )
        failed.lifecycle = LifecycleState.FAILED
        failed.current_operation = CurrentOperationSummary(
            "failure", "失败", '{"error":{"message":"请求超时","code":"timeout"}}'
        )
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(120, 24)) as pilot:
            await pilot.pause()
            rows = {
                item.session_key: str(item.query_one(Static).render())
                for item in app.query(NavigationItem)
                if item.kind == "session"
            }
            self.assertIn("[重连] 重试 1/4", rows[reconnecting.key])
            self.assertIn("[出错] 请求超时", rows[failed.key])
            self.assertTrue(all("{" not in row for row in rows.values()))

    async def test_session_row_clears_completion_when_next_turn_progress_arrives(self) -> None:
        snapshot = make_snapshot(1)
        process = snapshot.sessions[0].process
        network = NetworkEvidence(NetworkState.IDLE)
        machine = SessionStateMachine(900)
        machine.ingest(
            "session",
            [
                NormalizedEvent(10, "TURN_STARTED", "开始", turn_id="TURN_A", source_id="start"),
                NormalizedEvent(
                    11, "TURN_COMPLETED", "完成", turn_id="TURN_A", source_id="complete"
                ),
            ],
        )
        snapshot.instances[0].sessions[0] = machine.derive("session", process, network, 11)
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(120, 24)) as pilot:
            row = next(item for item in app.query(NavigationItem) if item.kind == "session")
            self.assertIn("✓", str(row.query_one(Static).render()))

            machine.ingest(
                "session",
                [NormalizedEvent(12, "TOOL_RUNNING", "执行", turn_id="TURN_B", source_id="tool")],
            )
            refreshed = make_snapshot(1)
            refreshed.instances[0].sessions[0] = machine.derive("session", process, network, 12)
            app._apply_snapshot(refreshed)
            await pilot.pause()

            rendered = str(row.query_one(Static).render())
            self.assertNotIn("✓", rendered)
            self.assertIn("执行中", rendered)

    async def test_sample_result_and_collector_error_follow_publication_lifecycle(self) -> None:
        snapshot = make_snapshot(1)
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(120, 24)) as pilot:
            refreshed = make_snapshot(1)
            refreshed.sessions[0].process.model = "gpt-worker-result"
            app.post_message(SampleCompleted(refreshed))
            await pilot.pause()

            self.assertIs(app.snapshot, refreshed)
            self.assertIn(
                "gpt-worker-result",
                str(app.query_one("#health-strip", Static).render()),
            )
            app._show_collector_error("socket probe failed")
            await app._clock_tick()
            self.assertIn(
                "状态更新遇到问题",
                str(app.query_one("#status-line", Static).render()),
            )

            app._finish_sample(snapshot, "")
            await pilot.pause()
            self.assertNotIn(
                "COLLECTOR ERROR",
                str(app.query_one("#status-line", Static).render()),
            )

    def test_session_status_and_markers_preserve_live_phase(self) -> None:
        session = make_snapshot(1).sessions[0]
        session.phase = "模型正在生成"
        session.alert = "PRE_REQUEST_STALL"
        session.alert_level = "警告"

        self.assertEqual(session_status(session), "模型正在生成")
        self.assertEqual(session_marker(session)[0], "△")

        session.alert = None
        session.alert_level = ""
        session.lifecycle = LifecycleState.COMPACTING
        session.phase = "正在压缩上下文"

        self.assertEqual(session_status(session), "正在压缩上下文")
        self.assertEqual(session_marker(session)[0], "C")

        session.lifecycle = LifecycleState.RUNNING_TOOL
        session.phase = "工具正在运行"
        session.current_operation = CurrentOperationSummary(
            "write",
            "写入文件",
            "workspace-a/result.txt",
        )

        self.assertEqual(session_status(session), "工具正在运行 · 写入文件")

        session.protocol_uncertain = True
        session.phase = "协议状态不确定"
        self.assertEqual(session_status(session), "状态更新中")
        self.assertEqual(session_marker(session)[0], "~")

        session.protocol_uncertain = False
        session.phase = "工具正在运行"
        previous_marker = session_marker(session)
        session.completeness = SessionCompleteness(
            lifecycle=AxisCompleteness("lifecycle", complete=False)
        )
        self.assertEqual(
            session_status(session),
            "工具正在运行 · 写入文件",
        )
        self.assertEqual(session_marker(session), previous_marker)

    def test_state_symbols_remain_distinct_without_color(self) -> None:
        session = make_snapshot(1).sessions[0]
        session.attention = AttentionState.APPROVAL
        session.attention_request = AttentionRequest(AttentionState.APPROVAL)
        self.assertEqual(session_marker(session)[0], "?")

        session.attention_request = None
        session.current_failure = FailureInfo("failure", "failed")
        self.assertEqual(session_marker(session)[0], "×")

        session.current_failure = None
        session.recovery = RecoveryState.RECONNECTING
        self.assertEqual(session_marker(session)[0], "↻")

        session.recovery = RecoveryState.NONE
        session.network.state = NetworkState.STALLED
        self.assertEqual(session_marker(session)[0], "!")

        session.process_exited = True
        session.events.append(NormalizedEvent(30.0, "SESSION_CLOSED", "会话已由 /new 关闭"))
        self.assertEqual(session_hidden_label(session), "已关闭")

    async def test_responsive_breakpoints_rows_and_terminal_floor(self) -> None:
        for size, compact in (
            ((120, 30), False),
            ((96, 24), False),
            ((80, 24), True),
            ((60, 20), True),
        ):
            with self.subTest(size=size):
                snapshot = make_snapshot(1)
                snapshot.sessions[0].current_operation = CurrentOperationSummary(
                    "shell",
                    "exec",
                    "pytest tests/test_core.py with a deliberately long suffix",
                    None,
                    tool_count=1,
                    file_count=2,
                )
                if size in {(80, 24), (60, 20)}:
                    terminal = TerminalSessionSummary(
                        "terminal-floor",
                        process_id="700",
                        status="running",
                        process_active=True,
                        capability=TerminalCapability.POLL_TRANSCRIPT,
                        chunks=(TerminalChunk("floor", 1.0, text="visible output\n"),),
                    )
                    snapshot.sessions[0].terminal_sessions = [terminal]
                    if size == (60, 20):
                        snapshot.sessions[0].terminal_sessions.append(
                            replace(terminal, terminal_id="terminal-floor-2")
                        )
                app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)
                async with app.run_test(size=size) as pilot:
                    await pilot.pause()
                    self.assertEqual(app.screen.has_class("compact"), compact)
                    self.assertEqual(app.query_one("#app-header", Static).size.height, 1)
                    self.assertFalse(app.query_one("#status-line", Static).display)
                    self.assertEqual(app.query_one(ShortcutFooter).size.height, 1)
                    row = next(item for item in app.query(NavigationItem) if item.kind == "session")
                    self.assertLessEqual(row.size.height, 2)

                    if size in {(80, 24), (60, 20)}:
                        await pilot.press("enter", "3")
                        await pilot.pause()
                        self.assertGreater(
                            app.query_one("#terminal-output", RichLog).size.height,
                            0,
                        )
                        self.assertEqual(
                            app.query_one("#terminal-list", DataTable).display,
                            size == (60, 20),
                        )

        small_snapshot = make_snapshot()
        small_app = CodexDeckApp(FakeEngine(small_snapshot), small_snapshot, sampling=False)
        async with small_app.run_test(size=(40, 10)) as pilot:
            await pilot.pause()
            self.assertTrue(small_app.screen.has_class("too-small"))
            self.assertIn(
                "终端尺寸过小",
                str(small_app.query_one("#too-small", Static).render()),
            )

    async def test_narrow_detail_keeps_input_focus_and_navigation_scroll_in_sync(self) -> None:
        snapshot = make_snapshot(16)
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)
        async with app.run_test(size=(72, 24)) as pilot:
            listing = app.query_one("#session-list", ListView)
            search = app.query_one("#search", Input)
            activity = app.query_one("#activity-panel", RichLog)
            output = app.query_one("#terminal-output", RichLog)
            footer = app.query_one(ShortcutFooter)

            for width, height in ((72, 24), (50, 20), (80, 24), (95, 24)):
                with self.subTest(width=width):
                    await pilot.resize_terminal(width, height)
                    listing.index = len(listing.children) - 2
                    await pilot.pause()
                    listing.scroll_end(animate=False, immediate=True, x_axis=False)
                    await pilot.pause()
                    selection = app.selected_key
                    scroll = listing.scroll_y
                    self.assertGreater(scroll, 0)
                    self.assertFalse(search.display)

                    await pilot.press("1")
                    self.assertIs(app.focused, activity)
                    self.assertEqual(footer.context, "activity")
                    keys = footer.query(".shortcut-key")
                    hints = " ".join(str(widget.render()) for widget in keys)
                    self.assertIn("Esc 返回", hints)
                    self.assertIn("! 待处理", hints)
                    self.assertIn("q 退出", hints)
                    self.assertTrue(all(widget.region.right <= footer.region.right for widget in keys))

                    await pilot.press("2")
                    self.assertIs(app.focused, output)
                    self.assertEqual(footer.context, "terminal-output")
                    self.assertEqual(search.value, "")
                    await pilot.press("escape")
                    self.assertIs(app.focused, listing)
                    self.assertEqual(app.selected_key, selection)
                    self.assertEqual(listing.scroll_y, scroll)

                    await pilot.press("/")
                    self.assertTrue(search.display)
                    self.assertIs(app.focused, search)
                    await pilot.press("escape", "enter")
                    self.assertIs(app.focused, output)
                    await pilot.click("#activity-tab")
                    self.assertEqual(footer.context, "activity")
                    await pilot.press("3")
                    self.assertIs(app.focused, output)
                    await pilot.press("/", "a", "enter")
                    self.assertIs(app.focused, output)
                    await pilot.press("escape")

    async def test_integrated_header_budget_and_two_line_long_rows(self) -> None:
        class ManagedFixture(CodexDeckApp):
            CSS_PATH = PROJECT_ROOT / "src/codexdeck/presentation/tui/codexdeck.tcss"

            def compose(self) -> ComposeResult:
                for title in ("Page tabs", "Quota summary"):
                    row = Static(title)
                    row.styles.height = 1
                    yield row
                yield from super().compose()

            def on_mount(self) -> None:
                self.default_screen.add_class("managed")

            def navigation_row_context(self, session: SessionHealth) -> str:
                return "配置目录·a-very-long-home"

        snapshot = make_snapshot(7)
        title = "编码任务：中文标题与Café混排" * 4
        for index, session in enumerate(snapshot.sessions):
            session.process.session_title = title
            if index:
                session.process.thread_relation = ThreadRelation(
                    parent_id=snapshot.sessions[index - 1].session_id, kind="subagent",
                )
        snapshot.sessions[-1].attention_request = AttentionRequest(AttentionState.APPROVAL)
        app = ManagedFixture(FakeEngine(snapshot), snapshot, sampling=False)
        app.expanded_threads.update(
            thread_branch_key(snapshot.instances[0], session.session_id)
            for session in snapshot.sessions[:-1]
        )
        async with app.run_test(size=(120, 30)) as pilot:
            for width, height, minimum in ((120, 30, 18), (96, 24, 12), (80, 24, 12), (50, 20, 8)):
                with self.subTest(width=width):
                    await pilot.resize_terminal(width, height)
                    await pilot.pause()
                    rows = tuple(row for row in app.query(NavigationItem) if row.kind == "session")
                    self.assertEqual(len(rows), 7)
                    self.assertTrue(all(row.size.height == 2 for row in rows))
                    for row in rows:
                        label = row.query_one(Static)
                        lines = str(label.render()).splitlines()
                        self.assertEqual(len(lines), 2)
                        self.assertLessEqual(max(map(cell_len, lines)), label.size.width)
                    branch_row = str(rows[-2].query_one(Static).render())
                    self.assertIn("▼ 1" if width in (96, 120) else "子代理", branch_row)
                    self.assertIn("编码任务", branch_row)
                    self.assertIn("a-very-long-home", str(rows[0].tooltip))
                    self.assertFalse(app.query_one("#app-header").display)

                    await pilot.press("1")
                    self.assertIn(title, str(app.query_one("#session-title", Static).tooltip))
                    log = app.query_one("#activity-panel", RichLog)
                    self.assertGreaterEqual(log.size.height, minimum)
                    await pilot.press("escape")

    async def test_rapid_resize_and_exit_at_the_terminal_floor(self) -> None:
        snapshot = make_snapshot(16)
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.press("1")
            detail = app.query_one("#activity-panel", RichLog)
            self.assertIs(app.focused, detail)

            for width, height in ((49, 20), (96, 24), (80, 19), (50, 20), (49, 20)):
                await pilot.resize_terminal(width, height)
            await pilot.press("q")

        self.assertIs(app.return_value, snapshot)

    async def test_light_theme_updates_existing_rows_and_logs(self) -> None:
        snapshot = make_snapshot(1)
        snapshot.sessions[0].events.append(NormalizedEvent(8.0, "WARNING", "warning example"))
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False, use_color=False)
        async with app.run_test(size=(120, 30)) as pilot:
            self.assertTrue(any(isinstance(item, NoColor) for item in app.get_line_filters()))
            self.assertTrue(app.screen.has_class("monochrome"))
            row = next(item for item in app.query(NavigationItem) if item.kind == "session")
            self.assertTrue(any(
                STATE_COLORS["muted"] in span.style for span in row._content.spans
            ))
            app._save_settings(replace(app.preferences, theme="textual-light"))
            await pilot.pause()
            self.assertIs(row, next(item for item in app.query(NavigationItem) if item.kind == "session"))
            self.assertTrue(any(
                LIGHT_STATE_COLORS["muted"] in span.style for span in row._content.spans
            ))
            log = app.query_one("#activity-panel", RichLog)
            self.assertIn(LIGHT_STATE_COLORS["warning"], str(log.lines))

    async def test_default_groups_sessions_by_workspace_with_home_context(self) -> None:
        snapshot = make_snapshot(2)
        snapshot.sessions[0].process.cwd = "/workspace/project-a"
        snapshot.sessions[1].process.cwd = "/workspace/project-b"
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            groups = [item for item in app.query(NavigationItem) if item.kind == "workspace"]
            self.assertEqual(len(groups), 2)
            labels = "\n".join(str(item.query_one(Static).render()) for item in groups)
            self.assertIn("/workspace/project-a", labels)
            self.assertIn("/workspace/project-b", labels)
            self.assertIn("个会话", labels)

    async def test_tabs_controls_and_search_are_application_managed(self) -> None:
        snapshot = make_snapshot()
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            await pilot.press("2")
            self.assertEqual(
                app.query_one("#detail-content", ContentSwitcher).current,
                "terminal-panel",
            )
            await pilot.press("?")
            await pilot.pause()
            self.assertEqual(len(app.screen_stack), 2)
            controls = "\n".join(str(item.render()) for item in app.screen.query(".control-detail"))
            self.assertIn("命令输出 搜索时跳到下一个匹配", controls)
            self.assertEqual(len(app.screen.query("#controls-runtime-strip")), 0)
            self.assertEqual(len(app.screen.query("#controls-runtime")), 0)
            await pilot.press("escape")
            search = app.query_one("#search", Input)
            search.value = "Session 2"
            await pilot.pause()
            self.assertEqual(len(app.query(NavigationItem)), 2)

        narrow_snapshot = make_snapshot(1)
        narrow = CodexDeckApp(FakeEngine(narrow_snapshot), narrow_snapshot, sampling=False)
        async with narrow.run_test(size=(60, 20)) as pilot:
            await pilot.pause()
            await pilot.press("?")
            await pilot.pause()
            dialog = narrow.screen.query_one("#controls-dialog")
            scroll = narrow.screen.query_one("#controls-scroll")
            self.assertLessEqual(dialog.size.width, 56)
            self.assertGreater(scroll.size.height, 0)
            self.assertGreater(scroll.virtual_size.height, scroll.size.height)
            await pilot.press("escape")
            self.assertEqual(len(narrow.screen_stack), 1)

    async def test_zooming_navigation_keeps_the_session_list_visible(self) -> None:
        snapshot = make_snapshot(2)
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            self.assertTrue(app.ENABLE_COMMAND_PALETTE)
            await pilot.press("ctrl+p")
            await pilot.pause()
            self.assertIsInstance(app.screen, CommandPalette)
            await pilot.press("escape")
            await pilot.pause()
            self.assertEqual(len(app.screen_stack), 1)

            await pilot.press("t")
            await pilot.pause()
            self.assertEqual(app.theme, "codexdeck-blue")

            session_list = app.query_one("#session-list", ListView)
            session_list.focus()
            await pilot.press("z")
            await pilot.pause()

            self.assertEqual(app.zoom_mode, "navigation")
            self.assertTrue(app.screen.has_class("zoom-navigation"))
            self.assertGreater(app.query_one("#navigation").size.width, 80)
            self.assertGreater(session_list.size.height, 0)
            self.assertFalse(app.query_one("#inspector").display)

            await pilot.press("z")
            await pilot.pause()
            self.assertEqual(app.zoom_mode, "")
            self.assertTrue(app.query_one("#inspector").display)

            await pilot.press("2")
            app.query_one("#terminal-panel").focus()
            await pilot.press("z")
            await pilot.pause()
            self.assertEqual(app.zoom_mode, "inspector")
            self.assertTrue(app.screen.has_class("zoom-inspector"))
            self.assertGreater(app.query_one("#inspector").size.width, 0)
            self.assertIn("已放大", str(app.query_one("#shortcut-status", Static).render()))
            await pilot.press("escape")
            await pilot.pause()
            self.assertEqual(app.zoom_mode, "")
            self.assertFalse(app.screen.has_class("zoom-inspector"))
            self.assertIn("已恢复", str(app.query_one("#shortcut-status", Static).render()))

            session_list.focus()
            await pilot.press("z")
            await pilot.resize_terminal(80, 24)
            await pilot.pause()
            self.assertTrue(app.compact)
            self.assertEqual(app.zoom_mode, "")
            self.assertFalse(app.screen.has_class("zoom-navigation"))

    async def test_footer_changes_with_focus_and_active_page(self) -> None:
        snapshot = make_snapshot(1)
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            footer = app.query_one(ShortcutFooter)
            rendered = " ".join(str(item.render()) for item in footer.query(".shortcut-key"))
            self.assertIn("Enter 打开", rendered)
            self.assertIn("会话", str(footer.query_one(".shortcut-mode").render()))
            quit_key = footer.query_one(".shortcut-quit")
            self.assertEqual(str(quit_key.render()), "q 退出")
            self.assertEqual(quit_key.region.right, footer.region.right)

            await pilot.press("3")
            await pilot.pause()
            rendered = " ".join(str(item.render()) for item in footer.query(".shortcut-key"))
            self.assertIn("n/N 匹配", rendered)
            self.assertNotIn("palette", rendered.lower())
            self.assertEqual(len(footer.query(".shortcut-quit")), 1)

            help_key = next(
                item
                for item in footer.query(".shortcut-key")
                if getattr(item, "trigger", "") == "question_mark"
            )
            await pilot.click(help_key)
            await pilot.pause()
            self.assertEqual(len(app.screen_stack), 2)
            await pilot.press("escape")

    async def test_terminal_tab_shows_read_only_transcript_and_preserves_scroll(self) -> None:
        snapshot = make_snapshot(1)
        chunks = tuple(
            TerminalChunk(
                f"source-{index}",
                float(index + 1),
                stream="stderr" if index == 20 else "stdout",
                text=f"line {index}\n",
                sequence=index,
            )
            for index in range(40)
        )
        snapshot.sessions[0].terminal_sessions = [
            TerminalSessionSummary(
                "terminal-1",
                process_id="777",
                command="server --watch",
                cwd="/work/repository",
                status="running",
                process_active=True,
                capability=TerminalCapability.POLL_TRANSCRIPT,
                association_status="ambiguous",
                correlation_source="call_id",
                retained_bytes=320,
                chunks=chunks,
            )
        ]
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.press("3")
            await pilot.pause()

            self.assertEqual(
                app.query_one("#detail-content", ContentSwitcher).current,
                "terminal-panel",
            )
            self.assertEqual(app.query_one("#terminal-list", DataTable).row_count, 1)
            header = str(app.query_one("#terminal-header", Static).render())
            self.assertNotIn("READ ONLY", header)
            self.assertNotIn("POLL", header)
            self.assertNotIn("AMBIGUOUS/call_id", header)
            self.assertNotIn("server --watch", header)
            log = app.query_one("#terminal-output", RichLog)
            rendered = "\n".join(line.text for line in log.lines)
            self.assertIn("/work/repository $ server --watch", rendered)
            self.assertIn("OUT │ line 0", rendered)
            self.assertIn("ERR │ line 20", rendered)
            self.assertIn("line 20", rendered)
            self.assertNotRegex(rendered, r"\d{2}:\d{2}:\d{2}")

            await pilot.press("enter")
            log.scroll_to(y=5, animate=False, immediate=True)
            await pilot.pause()
            previous_scroll = log.scroll_y
            selected = app.selected_session
            await pilot.press("j")
            self.assertGreaterEqual(log.scroll_y, previous_scroll)
            self.assertIs(app.selected_session, selected)
            await pilot.press("k")
            self.assertIs(app.selected_session, selected)
            app.follow = False
            refreshed = make_snapshot(1)
            refreshed.sessions[0].terminal_sessions = [
                replace(
                    snapshot.sessions[0].terminal_sessions[0],
                    chunks=chunks
                    + (TerminalChunk("source-new", 99.0, text="new line\n", sequence=99),),
                )
            ]
            app._apply_snapshot(refreshed)
            await pilot.pause()

            self.assertEqual(log.scroll_y, previous_scroll)
            self.assertIs(app.focused, log)
            await pilot.press("/")
            self.assertTrue(app.query_one("#terminal-search", Input).has_focus)
            await pilot.press("l", "i", "n", "e", "enter")
            self.assertEqual(app.query_one("#terminal-search", Input).value, "line")
            self.assertIn("匹配 1/", str(app.query_one("#terminal-header", Static).render()))
            first_match_scroll = log.scroll_y
            await pilot.press("n")
            self.assertGreaterEqual(log.scroll_y, first_match_scroll)

    async def test_terminal_tab_only_shows_current_background_processes(self) -> None:
        snapshot = make_snapshot(1)
        running = TerminalSessionSummary(
            "running-terminal",
            process_id="777",
            command="npm run dev",
            cwd="/workspace-a",
            status="running",
            process_active=True,
            capability=TerminalCapability.POLL_TRANSCRIPT,
            chunks=(TerminalChunk("running", 1.0, text="ready\n"),),
        )
        completed = TerminalSessionSummary(
            "completed-terminal",
            process_id="778",
            command="pytest",
            status="completed",
            capability=TerminalCapability.FINAL_TRANSCRIPT,
            chunks=(TerminalChunk("completed", 1.0, text="passed\n"),),
        )
        stale = replace(running, terminal_id="stale-terminal", process_id="779", stale=True)
        unconfirmed = replace(
            running,
            terminal_id="unconfirmed-terminal",
            process_id="780",
            process_active=False,
        )
        snapshot.sessions[0].terminal_sessions = [completed, running, stale, unconfirmed]
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.press("3")
            await pilot.pause()

            table = app.query_one("#terminal-list", DataTable)
            self.assertEqual(table.row_count, 1)
            header = str(app.query_one("#terminal-header", Static).render())
            self.assertIn("正在执行", header)
            self.assertNotIn("npm run dev", header)
            self.assertNotIn("pytest", header)
            rendered = "\n".join(
                line.text for line in app.query_one("#terminal-output", RichLog).lines
            )
            self.assertIn("/workspace-a $ npm run dev", rendered)
            self.assertIn("TTY │ ready", rendered)
            self.assertNotIn("passed", rendered)

            refreshed = make_snapshot(1)
            refreshed.sessions[0].terminal_sessions = [
                replace(running, status="completed", exit_code=0)
            ]
            app._apply_snapshot(refreshed)
            await pilot.pause()

            self.assertEqual(table.row_count, 0)
            self.assertIn(
                "当前没有运行中的后台进程",
                str(app.query_one("#terminal-header", Static).render()),
            )
            self.assertIn(
                "当前没有运行中的后台进程",
                "\n".join(line.text for line in app.query_one("#terminal-output", RichLog).lines),
            )

    async def test_terminal_prompt_keeps_complete_long_command_on_narrow_screen(self) -> None:
        snapshot = make_snapshot(1)
        command = (
            "python -m worker --config /workspace-a/config/production.toml "
            "--queue background-jobs --concurrency 12 --log-level debug"
        )
        snapshot.sessions[0].terminal_sessions = [
            TerminalSessionSummary(
                "terminal-long-command",
                process_id="777",
                command=command,
                cwd="/workspace-a",
                status="running",
                process_active=True,
                capability=TerminalCapability.POLL_TRANSCRIPT,
                chunks=(TerminalChunk("running", 1.0, text="ready\n"),),
            )
        ]
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(72, 24)) as pilot:
            await pilot.press("3")
            await pilot.pause()

            log = app.query_one("#terminal-output", RichLog)
            self.assertTrue(log.wrap)
            rendered = "\n".join(line.text for line in log.lines)
            visible = "\n".join(
                log.render_line(row).text.rstrip() for row in range(log.size.height)
            )
            self.assertIn(f"/workspace-a $ {command}", rendered.replace("\n", ""))
            self.assertNotIn("…", rendered)
            self.assertIn("/workspace-a $ python -m worker --config", visible)
            self.assertIn("/workspace-a/config/production.toml --queue background-jobs", visible)
            self.assertIn("--concurrency 12 --log-level debug", visible)
            self.assertIn("TTY │ ready", visible)
            self.assertLessEqual(log.virtual_size.height, log.size.height)

    async def test_terminal_reflows_after_hidden_tab_and_resize(self) -> None:
        snapshot = make_snapshot(1)
        command = "python -m worker --config /workspace-a/config.toml"
        snapshot.sessions[0].terminal_sessions = [
            TerminalSessionSummary(
                "terminal-reflow",
                root_call_id="call-reflow",
                process_id="17",
                command=command,
                cwd="/workspace-a",
                status="running",
                process_active=True,
                capability=TerminalCapability.POLL_TRANSCRIPT,
                chunks=(TerminalChunk("chunk-1", 10.0, "stdout", "ready\n", 1),),
            )
        ]
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            await pilot.press("3")
            await pilot.pause(0.1)
            log = app.query_one("#terminal-output", RichLog)
            visible = "\n".join(log.render_line(row).text for row in range(log.size.height))
            self.assertIn("python -m worker --config", visible)
            self.assertGreaterEqual(log.virtual_size.width, 24)

            await pilot.resize_terminal(50, 20)
            await pilot.pause(0.1)
            await pilot.resize_terminal(120, 30)
            await pilot.pause(0.1)
            visible = "\n".join(log.render_line(row).text for row in range(log.size.height))
            self.assertIn("python -m worker --config", visible)
            self.assertIn("OUT │ ready", visible)
            self.assertGreaterEqual(log.virtual_size.width, 24)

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

            # Clicking Quit while #search Input is focused must exit instead of typing 'q'
            await pilot.press("slash")
            await pilot.pause()
            search = app.query_one("#search", Input)
            self.assertTrue(search.has_focus)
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


def _kind(item: object) -> str:
    return str(item.get("kind", "")) if isinstance(item, dict) else str(item.kind)


if __name__ == "__main__":
    unittest.main()
