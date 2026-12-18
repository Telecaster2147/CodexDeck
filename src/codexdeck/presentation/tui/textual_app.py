"""Textual application for the interactive CodexDeck monitor."""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from threading import Thread
from typing import ClassVar, cast

from rich.text import Text
from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.command import CommandPalette
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.filter import LineFilter, NoColor
from textual.geometry import Size
from textual.message import Message
from textual.timer import Timer
from textual.widgets import ContentSwitcher, DataTable, Input, ListView, RichLog, Static, Tabs

from codexdeck.config import TUI_CLOCK_INTERVAL, TUI_EVENT_POLL_INTERVAL, VERSION
from codexdeck.engine import MonitorEngine
from codexdeck.models import MonitorSnapshot, SessionHealth, SilenceState
from codexdeck.preferences import (
    CodexDeckPreferences,
    load_preferences,
    preferences_path,
    save_preferences,
)
from codexdeck.presentation.attention import attention_queue
from codexdeck.presentation.source_location import clipboard_terminal_location
from codexdeck.presentation.tui.activity import _timeline_line as _timeline_line
from codexdeck.presentation.tui.activity import timeline_entries as timeline_entries
from codexdeck.presentation.tui.controls import (
    APP_BINDINGS,
    ControlsScreen,
    DeckCommandProvider,
    SettingsScreen,
    ShortcutFooter,
    build_monitor_palette_commands,
)
from codexdeck.presentation.tui.controls import BINDING_KEY_LABELS as BINDING_KEY_LABELS
from codexdeck.presentation.tui.controls import binding_key_label as binding_key_label
from codexdeck.presentation.tui.controls import keyboard_reference as keyboard_reference
from codexdeck.presentation.tui.i18n import normalize_language, t
from codexdeck.presentation.tui.inspector import SessionInspector
from codexdeck.presentation.tui.inspector import user_notice as user_notice
from codexdeck.presentation.tui.navigation import (
    NavigationItem,
    active_group_keys,
    navigation_rows,
    navigation_tree,
    session_is_visible,
    session_status,
    session_title,
    thread_branch_key,
    thread_workspace,
    workspace_group_key,
)
from codexdeck.presentation.tui.navigation import session_hidden_label as session_hidden_label
from codexdeck.presentation.tui.navigation import session_marker as session_marker
from codexdeck.presentation.tui.sampling import SamplingCoordinator
from codexdeck.presentation.tui.startup import (
    STARTUP_DURATION,
    STARTUP_FRAME_INTERVAL,
    STARTUP_MIN_DURATION,
    StartupOverlay,
    startup_renderable,
)
from codexdeck.presentation.tui.terminal_panel import TerminalLog, TerminalPanel
from codexdeck.presentation.tui.theme import CUSTOM_THEMES, state_colors
from codexdeck.presentation.tui.theme import ensure_wt_truecolor as ensure_wt_truecolor
from codexdeck.presentation.tui.thread_tree import dashboard_sessions
from codexdeck.utils import operator_text


class SampleCompleted(Message):
    """Deliver a sampling result back to the Textual message loop."""

    def __init__(
        self,
        snapshot: MonitorSnapshot | None,
        error: str = "",
    ) -> None:
        self.snapshot = snapshot
        self.error = error
        super().__init__()


class CodexDeckApp(App[MonitorSnapshot]):
    """Persistent multi-panel Textual monitor."""

    CSS_PATH = Path(__file__).with_name("codexdeck.tcss")
    ENABLE_COMMAND_PALETTE = True
    COMMANDS = {DeckCommandProvider}
    BINDINGS: ClassVar[list[Binding | tuple[str, str] | tuple[str, str, str]]] = list(APP_BINDINGS)
    STARTUP_FRAME_INTERVAL = STARTUP_FRAME_INTERVAL
    STARTUP_DURATION = STARTUP_DURATION
    STARTUP_MIN_DURATION = STARTUP_MIN_DURATION

    def __init__(
        self,
        engine: MonitorEngine,
        snapshot: MonitorSnapshot,
        *,
        use_color: bool = True,
        flat: bool = False,
        sampling: bool = True,
        startup_animation: bool = False,
        preferences: CodexDeckPreferences | None = None,
        preferences_file: Path | None = None,
        prepare_on_start: bool = False,
    ) -> None:
        ensure_wt_truecolor(use_color=use_color)
        super().__init__(ansi_color=True)
        self._strip_color = NoColor() if not use_color and not self.no_color else None
        for theme in CUSTOM_THEMES:
            self.register_theme(theme)
        preferences = preferences or CodexDeckPreferences(
            startup_animation=startup_animation,
        )
        self.engine = engine
        self.snapshot = snapshot
        self.preferences = preferences
        self.language: str = normalize_language(preferences.language)
        self._flat_override = flat
        self.grouped = preferences.group_sessions and not flat
        self.show_hidden = preferences.show_hidden_sessions
        self.sampling = sampling
        self.startup_animation_enabled = preferences.startup_animation
        self.notifications_enabled = preferences.notifications
        self.preferences_file = preferences_file
        self.prepare_on_start = prepare_on_start
        self.collapsed: set[str] = set()
        self.expanded_threads: set[str] = set()
        self.selected_key = ""
        self.selected_session: SessionHealth | None = None
        self.follow = preferences.follow_output
        self.zoom_mode = ""
        self.compact = False
        self.compact_detail = False
        self._navigation_scroll_y = 0.0
        self._monitor_closing = False
        self.rebuilding = False
        self.navigation_dirty = False
        self.sampling_coordinator = SamplingCoordinator.starting_at(
            self.engine.interval,
            time.monotonic(),
        )
        self._monitor_reflow_timer: Timer | None = None
        self._resize_was_at_end = True
        self._resize_scroll_y = 0.0
        self._resize_reflow_attempts = 0
        self._terminal_reflow_attempts = 0
        self._activity_tab_was_at_end = True
        self._activity_tab_scroll_y = 0.0
        self._activity_tab_reflow_attempts = 0
        self._collector_error = ""
        self._status_message = ""
        self._status_message_until = 0.0
        self._header_signature: tuple[object, ...] | None = None
        self._counts_snapshot: MonitorSnapshot | None = None
        self._counts_cache: dict[bool, tuple[int, int, int, int]] = {}
        self._inspector_initialized = False
        self._nav_has_items = False
        self._status_line_value = ""
        self._startup_frame = 0
        self._startup_started_at = 0.0
        self._startup_visible = self.startup_animation_enabled
        self._startup_animation_complete = not self.startup_animation_enabled
        self._startup_data_ready = not prepare_on_start
        self._initial_preparing = prepare_on_start
        self._startup_interval: Timer | None = None
        self._startup_timer: Timer | None = None
        self.theme = preferences.theme

    def get_line_filters(self) -> Sequence[LineFilter]:
        filters = super().get_line_filters()
        return (*filters, self._strip_color) if self._strip_color is not None else filters

    def _theme_colors(self):
        return state_colors(self.current_theme.dark, self.current_theme.name)

    def compose(self) -> ComposeResult:
        lang = self.language
        yield Static(id="app-header")
        yield Static(t("app.too_small", lang), id="too-small")
        with Horizontal(id="workspace"):
            with Vertical(id="navigation"):
                yield Input(
                    placeholder=t("app.search.sessions", lang),
                    id="search",
                    classes="settled",
                )
                yield ListView(id="session-list")
            yield SessionInspector(id="inspector")
        yield Static("", id="status-line")
        yield ShortcutFooter(id="shortcut-footer")
        yield StartupOverlay(id="startup-overlay")

    async def on_mount(self) -> None:
        self._set_layout(self.size)
        self._sync_panel_titles()
        overlay = self.query_one(StartupOverlay)
        if self._startup_visible:
            self._startup_started_at = time.monotonic()
            self._render_startup()
            self._startup_interval = self.set_interval(
                self.STARTUP_FRAME_INTERVAL,
                self._advance_startup,
            )
            self._startup_timer = self.set_timer(
                self.STARTUP_DURATION,
                self._complete_startup_animation,
            )
        else:
            overlay.display = False
        self._update_header()
        self._update_status_line()
        self._update_shortcut_footer()
        await self._rebuild_navigation()
        if self._monitor_closing:
            return
        if not self.screen.has_class("too-small"):
            self.query_one("#session-list", ListView).focus()
        self.set_interval(TUI_CLOCK_INTERVAL, self._clock_tick)
        if self.sampling:
            self.set_interval(TUI_EVENT_POLL_INTERVAL, self._poll_live_events)
        if self.prepare_on_start and self.sampling_coordinator.begin_initial():
            Thread(
                target=self._initial_sample_worker,
                name="codexdeck-initial-sample",
                daemon=True,
            ).start()

    def _sync_panel_titles(self) -> None:
        try:
            self.query_one("#navigation").border_title = t("app.panel.sessions", self.language)
            self.query_one("#inspector").border_title = t("app.panel.inspector", self.language)
        except NoMatches:
            return

    def on_key(self, event: events.Key) -> None:
        if not self._startup_visible:
            return
        if event.key == "ctrl+c":
            self.action_request_quit()
        else:
            self._dismiss_startup()
            if (event.key == "question_mark" or event.character == "?") and self.check_action("help", ()):
                self.action_help()
            elif event.key == "s" and self.check_action("settings", ()):
                self.action_settings()
        event.stop()
        event.prevent_default()

    def _render_startup(self) -> None:
        if not self._startup_visible:
            return
        compact = self.size.width < 96 or self.size.height < 28
        try:
            overlay = self.query_one(StartupOverlay)
        except NoMatches:
            self._stop_startup()
            return
        overlay.update(
            startup_renderable(
                self._startup_frame,
                compact=compact,
                language=self.language,
                colors=self._theme_colors(),
            )
        )

    def _advance_startup(self) -> None:
        if not self._startup_visible:
            return
        self._startup_frame += 1
        self._render_startup()

    def _complete_startup_animation(self) -> None:
        self._startup_animation_complete = True
        if self._startup_data_ready:
            self._dismiss_startup()

    def _dismiss_startup(self) -> None:
        if not self._startup_visible:
            return
        self._stop_startup()
        try:
            self.query_one(StartupOverlay).display = False
        except NoMatches:
            return

    def _stop_startup(self) -> None:
        self._startup_visible = False
        if self._startup_interval is not None:
            self._startup_interval.stop()
            self._startup_interval = None
        if self._startup_timer is not None:
            self._startup_timer.stop()
            self._startup_timer = None

    async def _clock_tick(self) -> None:
        """Refresh display-only ages without invoking any collector."""
        if self.rebuilding or self._monitor_closing:
            return
        try:
            self._update_header()
            self._update_status_line()
        except NoMatches:
            return
        await self._rebuild_navigation()
        if self.selected_session is not None:
            try:
                self.query_one(SessionInspector).refresh_session_header(self.selected_session)
            except NoMatches:
                return

    def _set_layout(self, size: Size) -> None:
        screen = self.default_screen
        wide = size.width > 140
        standard = 96 <= size.width <= 120
        compact = size.width < 96
        was_small = screen.has_class("too-small")
        too_small = size.width < 50 or size.height < 20
        focused = screen.focused
        inside_details = focused is not None and any(
            node.id == "inspector" for node in focused.ancestors_with_self
        )
        if compact and not self.compact and not was_small:
            self.compact_detail = inside_details
        self.compact = compact
        if self.compact and self.zoom_mode:
            self._set_zoom("")
        screen.set_class(wide, "wide")
        screen.set_class(standard, "standard")
        screen.set_class(compact, "compact")
        screen.set_class(compact and self.compact_detail, "detail-open")
        screen.set_class(too_small, "too-small")
        screen.set_class(size.height < 24, "dense")
        screen.set_class(self.no_color or self._strip_color is not None, "monochrome")
        if too_small:
            screen.set_focus(None)
        elif was_small:
            self._restore_focus_after_small()

    def _restore_focus_after_small(self) -> None:
        if self.compact and self.compact_detail:
            self._focus_detail()
        else:
            self.default_screen.set_focus(
                self.default_screen.query_one("#session-list", ListView), scroll_visible=False,
            )

    def on_resize(self, event: events.Resize) -> None:
        if self._monitor_closing:
            return
        self._render_startup()
        if not self._is_mounted:
            return
        if self.selected_session and self._monitor_reflow_timer is None:
            try:
                log = self.query_one("#activity-panel", RichLog)
            except NoMatches:
                return
            self._resize_was_at_end = log.is_vertical_scroll_end
            self._resize_scroll_y = log.scroll_y
        self._set_layout(event.size)
        self._update_header(width=event.size.width)
        self._update_shortcut_footer(width=event.size.width)
        if self._monitor_reflow_timer is not None:
            self._monitor_reflow_timer.stop()
        self._monitor_reflow_timer = self.set_timer(0.05, self._reflow_activity_after_resize)
        self.call_later(self._rebuild_navigation)

    def _reflow_activity_after_resize(self) -> None:
        self._monitor_reflow_timer = None
        if self._monitor_closing:
            return
        try:
            active_tab = self.query_one("#detail-tabs", Tabs).active
        except NoMatches:
            return
        if active_tab == "terminal-tab":
            self._terminal_reflow_attempts = 0
            self._reflow_terminal_after_layout()
            return
        self._resize_reflow_attempts = 0
        self._reflow_activity_after_layout()

    def _reflow_activity_after_layout(self) -> None:
        try:
            log = self.query_one("#activity-panel", RichLog)
        except NoMatches:
            return
        if log.size.width < 24:
            if self._resize_reflow_attempts < 3:
                self._resize_reflow_attempts += 1
                self.set_timer(0.02, self._reflow_activity_after_layout)
            return
        self._reflow_selected_activity(
            was_at_end=self._resize_was_at_end,
            scroll_y=self._resize_scroll_y,
        )

    def _reflow_selected_activity(
        self,
        *,
        was_at_end: bool | None = None,
        scroll_y: float | None = None,
    ) -> None:
        if not self.selected_session:
            return
        instance = next(
            (
                entry
                for entry in self.snapshot.instances
                if entry.instance_id == self.selected_session.instance_id
            ),
            None,
        )
        try:
            inspector = self.query_one(SessionInspector)
            log = self.query_one("#activity-panel", RichLog)
        except NoMatches:
            return
        if log.size.width <= 1:
            return
        inspector.reflow_activity(
            self.selected_session,
            instance,
            follow=self.follow,
            was_at_end=log.is_vertical_scroll_end if was_at_end is None else was_at_end,
            scroll_y=log.scroll_y if scroll_y is None else scroll_y,
        )

    def _reflow_terminal_after_layout(self) -> None:
        try:
            panel = self.query_one(TerminalPanel)
        except NoMatches:
            return
        if panel.reflow(follow=self.follow):
            return
        if self._terminal_reflow_attempts < 3:
            self._terminal_reflow_attempts += 1
            self.set_timer(0.02, self._reflow_terminal_after_layout)

    def _session_counts(self, *, include_hidden: bool = False) -> tuple[int, int, int, int]:
        if self._counts_snapshot is not self.snapshot:
            self._counts_cache.clear()
            self._counts_snapshot = self.snapshot
        if include_hidden in self._counts_cache:
            return self._counts_cache[include_hidden]
        sessions = dashboard_sessions(self.snapshot)
        visible = [s for s in sessions if include_hidden or session_is_visible(s)]
        hidden = len(sessions) - len(visible)
        pending = len(attention_queue(visible))
        issues = sum(
            bool(s.current_failure or s.attention_request or s.alert)
            or s.network.state.value == "STALLED"
            or s.silence.state in {SilenceState.STALL_SUSPECT, SilenceState.OBSERVER_BLIND}
            for s in visible
        )
        result = len(visible), hidden, pending, issues
        self._counts_cache[include_hidden] = result
        return result

    def _update_header(self, *, width: int | None = None) -> None:
        lang = self.language
        visible_count, hidden, pending, issues = self._session_counts()
        resolved = self.size.width if width is None else width
        tight, compact_hdr = resolved < 72, resolved < 58
        colors = self._theme_colors()
        signature = (visible_count, hidden, issues, pending, self.show_hidden, tight, compact_hdr, colors["info"], lang)
        if signature == self._header_signature:
            return
        sfx = "_compact" if compact_hdr else ""
        text = Text(t("app.brand", lang), style=f"bold {colors['info']}", overflow="ellipsis", no_wrap=True)
        text.append(f"  {t(f'header.sessions{sfx}', lang, count=visible_count)}  ")
        text.append(t(f"header.pending{sfx}", lang, count=pending), style=colors["warning"] if pending else "")
        text.append(f"  {t(f'header.issues{sfx}', lang, count=issues)}", style=colors["error"] if issues else "")
        if tight:
            hidden_key = "header.hidden_compact" if compact_hdr else "header.hidden_short"
            text.append(f"  {t(hidden_key, lang, count=hidden)}", style=colors["muted"])
        else:
            text.append(f"  {t('header.hidden_long', lang, count=hidden)}  ", style=colors["muted"])
            text.append(t("header.mode_all" if self.show_hidden else "header.mode_active", lang), style=colors["muted"])
        self.query_one("#app-header", Static).update(text)
        self._header_signature = signature

    def _update_metrics(self) -> None:
        self._update_header()

    def _live_status(self) -> str:
        lang = self.language
        if self._collector_error:
            return t("status.collector_error", lang)
        if self._status_message and time.monotonic() < self._status_message_until:
            return self._status_message
        observer = self.sampling_coordinator.summary(time.monotonic())
        if observer.degraded:
            return t("status.collector_delayed", lang)
        return t("status.follow_on" if self.follow else "status.follow_off", lang)

    def _update_status_line(self) -> None:
        value = self._live_status()
        if value == self._status_line_value:
            return
        self._status_line_value = value
        try:
            self.query_one("#status-line", Static).update(value)
            self.query_one(ShortcutFooter).set_status(value)
        except NoMatches:
            return

    def _set_status_message(self, message: str, duration: float = 3.0) -> None:
        self._status_message = message
        self._status_message_until = time.monotonic() + duration
        if self._is_mounted:
            self._update_status_line()

    def _footer_context(self) -> str:
        focused = self.default_screen.focused
        focused_ids = {
            node.id
            for node in (focused.ancestors_with_self if focused is not None else ())
            if node.id
        }
        if self.compact and not self.compact_detail:
            return "search" if "search" in focused_ids else "navigation"
        if "search" in focused_ids or "terminal-search" in focused_ids:
            return "search"
        if "navigation" in focused_ids:
            return "navigation"
        active = self.query_one("#detail-tabs", Tabs).active
        if active == "terminal-tab":
            return "terminal-list" if "terminal-list" in focused_ids else "terminal-output"
        return "activity"

    def _update_shortcut_footer(self, *, width: int | None = None) -> None:
        if not self._is_mounted or self._monitor_closing or not self.screen_stack:
            return
        try:
            context = self._footer_context()
            self.query_one(ShortcutFooter).show_context(
                context,
                width=self.size.width if width is None else width,
                back_available=(
                    (self.compact_detail or bool(self.zoom_mode))
                    and context not in {"navigation", "search"}
                ),
                status_text=self._live_status(),
                has_sessions=self._nav_has_items,
            )
        except NoMatches:
            return

    def deck_palette_commands(self) -> list[tuple[str, str, Callable[[], object]]]:
        """Bilingual palette commands for F1 monitor; Dashboard subclasses extend this."""

        return build_monitor_palette_commands(self)

    def action_command_palette(self) -> None:
        """Open the Textual command palette with a localized placeholder."""

        if self.use_command_palette and not CommandPalette.is_open(cast("App[object]", self)):
            self.push_screen(
                CommandPalette(
                    id="--command-palette",
                    placeholder=t("palette.placeholder", self.language),
                )
            )

    def _on_language_changed(self) -> None:
        """Hook called after self.language changes; subclasses like Dashboard extend this."""

        if not self._is_mounted or self._monitor_closing:
            return
        self._sync_panel_titles()
        try:
            self.query_one("#too-small", Static).update(t("app.too_small", self.language))
            self.query_one("#search", Input).placeholder = t("app.search.sessions", self.language)
            self.query_one(SessionInspector).apply_language(self.language)
        except NoMatches:
            return
        self._header_signature = None
        self._status_line_value = ""
        self._update_header()
        self._update_status_line()
        self._update_shortcut_footer()
        self._show_selected_session()
        self.call_later(self._rebuild_navigation)

    def action_toggle_language(self) -> None:
        next_lang = "en" if self.language == "zh" else "zh"
        self._apply_live_preferences(replace(self.preferences, language=next_lang))

    def navigation_row_context(self, session: SessionHealth) -> str:
        """Optional right-aligned context supplied by the integrated monitor."""
        return ""

    def _navigation_label_width(self) -> int:
        full_width = max(1, self.size.width - 8)
        if self.compact or self.zoom_mode == "navigation":
            return full_width
        if self.size.width > 140:
            return min(42, full_width)
        if self.size.width <= 120:
            return min(32, full_width)
        return min(36, full_width)

    def on_descendant_focus(self, event: events.DescendantFocus) -> None:
        self._update_shortcut_footer()

    async def _rebuild_navigation(self) -> None:
        if self._monitor_closing:
            return
        if self.rebuilding:
            self.navigation_dirty = True
            return
        self.rebuilding = True
        self.navigation_dirty = False
        try:
            list_view = self.query_one("#session-list", ListView)
            query = self.query_one("#search", Input).value.strip()
            rows = navigation_rows(
                self.snapshot,
                query=query,
                grouped=self.grouped,
                show_hidden=self.show_hidden,
                collapsed=self.collapsed,
                expanded_threads=self.expanded_threads,
                width=self._navigation_label_width(),
                colors=self._theme_colors(),
                session_context=self.navigation_row_context,
                language=self.language,
            )
            previous = self.selected_key
            current_items = [item for item in list_view.children if isinstance(item, NavigationItem)]
            keys = [row.key_value for row in rows]
            stable_structure = [item.key_value for item in current_items] == keys
            if stable_structure:
                for current, updated in zip(current_items, rows, strict=True):
                    current.update_from(updated)
                items = current_items
            else:
                items = [NavigationItem(row) for row in rows]
                await list_view.clear()
                if self._monitor_closing or not list_view.is_attached:
                    return
                if items:
                    await list_view.extend(items)
            if self._monitor_closing or not list_view.is_attached:
                return
            if keys:
                index = (
                    keys.index(previous)
                    if previous in keys
                    else next(
                        (position for position, item in enumerate(items) if item.kind == "session"),
                        0,
                    )
                )
                if list_view.index != index:
                    list_view.index = index
                self._select_item(items[index])
            elif not stable_structure or not self._inspector_initialized:
                self.selected_key = ""
                self.selected_session = None
                self._inspector_initialized = True
                self.query_one(SessionInspector).show_session(None, None, follow=self.follow)
            has_items = bool(keys)
            if has_items != self._nav_has_items:
                self._nav_has_items = has_items
                self._update_shortcut_footer()
        except NoMatches:
            # Layout callbacks can overlap Textual unmounting the monitor.
            return
        finally:
            self.rebuilding = False
        if self.navigation_dirty:
            self.call_later(self._rebuild_navigation)

    def _select_item(self, item: NavigationItem) -> None:
        self.selected_key = item.key_value
        if item.kind == "ancestor":
            if self.selected_session is not None:
                self.selected_session = None
                self.engine.pin_session(None)
                self.query_one(SessionInspector).show_session(None, None, follow=self.follow)
            return
        if item.kind != "session":
            return
        session = next(
            (entry for entry in self.snapshot.sessions if entry.key == item.session_key),
            None,
        )
        instance = next(
            (entry for entry in self.snapshot.instances if entry.instance_id == item.instance_id),
            None,
        )
        changed = session is not self.selected_session
        self.selected_session = session
        if changed:
            self._inspector_initialized = True
            self.engine.pin_session(session)
            self.query_one(SessionInspector).show_session(session, instance, follow=self.follow)

    def on_list_view_highlighted(self, event: ListView.Highlighted) -> None:
        if not self.rebuilding and isinstance(event.item, NavigationItem):
            self._select_item(event.item)

    async def on_list_view_selected(self, event: ListView.Selected) -> None:
        if not isinstance(event.item, NavigationItem):
            return
        if event.item.kind == "ancestor":
            await self.action_toggle_agents()
        elif event.item.kind == "workspace":
            if event.item.key_value in self.collapsed:
                self.collapsed.remove(event.item.key_value)
            else:
                self.collapsed.add(event.item.key_value)
            await self._rebuild_navigation()
        elif event.item.kind == "session" and self.compact:
            self._open_compact_detail()
            self._focus_detail()
            self._schedule_detail_reflow()

    def _open_compact_detail(self) -> None:
        if not self.compact or self.compact_detail:
            return
        self._navigation_scroll_y = self.query_one("#session-list", ListView).scroll_y
        self.query_one("#search", Input).add_class("settled")
        self.compact_detail = True
        self.screen.add_class("detail-open")

    def _focus_detail(self) -> None:
        screen = self.default_screen
        if screen.query_one("#detail-tabs", Tabs).active == "terminal-tab":
            screen.query_one(TerminalPanel).focus_transcript()
        else:
            screen.set_focus(screen.query_one("#activity-panel", RichLog), scroll_visible=False)
        self._update_shortcut_footer()

    def _schedule_detail_reflow(self) -> None:
        if self.query_one("#detail-tabs", Tabs).active == "activity-tab":
            self._activity_tab_reflow_attempts = 0
            self.call_after_refresh(self._reflow_activity_after_tab_show)
        else:
            self._terminal_reflow_attempts = 0
            self.call_after_refresh(self._reflow_terminal_after_layout)

    async def action_toggle_agents(self) -> None:
        list_view = self.query_one("#session-list", ListView)
        if not list_view.has_focus:
            return
        item = list_view.highlighted_child
        if not isinstance(item, NavigationItem) or not item.branch_key:
            return
        key = item.branch_key
        if key in self.expanded_threads:
            self.expanded_threads.remove(key)
        else:
            self.expanded_threads.add(key)
        await self._rebuild_navigation()

    def on_tabs_tab_activated(self, event: Tabs.TabActivated) -> None:
        if event.tabs.id == "detail-tabs" and not self._monitor_closing:
            self._activate_detail(event.tab.id == "terminal-tab")

    def _activate_detail(self, terminal: bool) -> None:
        switcher = self.query_one("#detail-content", ContentSwitcher)
        target = "terminal-panel" if terminal else "activity-panel"
        if switcher.current == target:
            return
        focused = self.focused
        if terminal:
            self._remember_activity_scroll()
        switcher.current = target
        if focused is not None and focused.id in {
            "activity-panel", "terminal-list", "terminal-output", "terminal-search",
        }:
            self._focus_detail()
        if not self.compact or self.compact_detail:
            self._schedule_detail_reflow()
        self._update_shortcut_footer()

    def _remember_activity_scroll(self) -> None:
        log = self.query_one("#activity-panel", RichLog)
        if log.size.width > 1 and log.is_on_screen:
            self._activity_tab_was_at_end = log.is_vertical_scroll_end or (
                self.follow and log.scroll_y == 0 and not log.has_focus
            )
            self._activity_tab_scroll_y = log.scroll_y

    def _reflow_activity_after_tab_show(self) -> None:
        if self._monitor_closing:
            return
        try:
            if self.query_one("#detail-tabs", Tabs).active != "activity-tab":
                return
            log = self.query_one("#activity-panel", RichLog)
        except NoMatches:
            return
        if not log.display or log.size.width < 24:
            if self._activity_tab_reflow_attempts < 3:
                self._activity_tab_reflow_attempts += 1
                self.set_timer(0.02, self._reflow_activity_after_tab_show)
            return
        self._reflow_selected_activity(
            was_at_end=self._activity_tab_was_at_end,
            scroll_y=self._activity_tab_scroll_y,
        )
        if self.follow and self._activity_tab_was_at_end:
            self.call_after_refresh(self._follow_activity_after_layout)

    def _follow_activity_after_layout(self) -> None:
        try:
            self.query_one("#activity-panel", RichLog).scroll_end(
                animate=False, immediate=True, x_axis=False,
            )
        except NoMatches:
            return

    async def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "search":
            await self._rebuild_navigation()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id != "search" or self._monitor_closing:
            return
        event.input.add_class("settled")
        self.screen.set_focus(self.query_one("#session-list", ListView), scroll_visible=False)
        self._update_shortcut_footer()

    def action_request_quit(self) -> None:
        self._monitor_closing = True
        self._stop_startup()
        if self._monitor_reflow_timer is not None:
            self._monitor_reflow_timer.stop()
        self.exit(self.snapshot)

    def action_help(self) -> None:
        self.push_screen(ControlsScreen(version=VERSION, language=self.language))

    def action_settings(self) -> None:
        self.push_screen(
            SettingsScreen(
                preferences=self.preferences,
                version=VERSION,
                on_change=self._apply_live_preferences,
            ),
            self._on_settings_closed,
        )

    def _on_settings_closed(self, _: CodexDeckPreferences | None) -> None:
        if self._is_mounted and not self._monitor_closing:
            self._update_shortcut_footer()

    def _apply_live_preferences(self, preferences: CodexDeckPreferences | None) -> str:
        if preferences is None:
            return ""
        if self.preferences_file is not None:
            try:
                save_preferences(preferences, self.preferences_file)
            except OSError as error:
                self._set_status_message(
                    t("status.settings_save_failed", self.language, error=error)
                )
                return str(error)
        previous_language = self.language
        self.preferences = preferences
        self.language = normalize_language(preferences.language)
        self.startup_animation_enabled = preferences.startup_animation
        self.notifications_enabled = preferences.notifications
        self.grouped = preferences.group_sessions and not self._flat_override
        self.show_hidden = preferences.show_hidden_sessions
        self.follow = preferences.follow_output
        self.theme = preferences.theme
        if self._is_mounted:
            try:
                self.query_one("#activity-panel", RichLog).auto_scroll = self.follow
                self.query_one("#terminal-output", TerminalLog).auto_scroll = self.follow
            except NoMatches:
                pass
            if self.language != previous_language:
                self._on_language_changed()
            else:
                self._header_signature = None
                self._update_header()
                self._update_status_line()
                self._show_selected_session()
                self.call_later(self._rebuild_navigation)
        self._set_status_message(t("status.settings_saved", self.language))
        return ""

    def _save_settings(self, preferences: CodexDeckPreferences | None) -> None:
        self._apply_live_preferences(preferences)

    def action_copy_location(self) -> None:
        if self.selected_session is None:
            self._set_status_message(t("status.no_session_selected", self.language))
            return
        location = clipboard_terminal_location(
            self.selected_session.process,
            language=self.language,
        )
        self.copy_to_clipboard(location)
        self._set_status_message(
            t(
                "status.copied_location",
                self.language,
                location=operator_text(location, max_cells=48),
            )
        )

    def action_search(self) -> None:
        if self.screen.has_class("too-small"):
            return
        if self._footer_context().startswith("terminal-"):
            self.query_one(TerminalPanel).action_search()
            return
        if self.compact and self.compact_detail:
            self._return_to_navigation()
        elif self.zoom_mode == "inspector":
            self._set_zoom("")
        search = self.query_one("#search", Input)
        search.remove_class("settled")
        self.screen.set_focus(search)

    def action_cursor_down(self) -> None:
        focused = self.focused
        if isinstance(focused, (RichLog, VerticalScroll)):
            focused.scroll_relative(y=1, animate=False, immediate=True)
        elif isinstance(focused, DataTable):
            focused.action_cursor_down()
        else:
            self.query_one("#session-list", ListView).action_cursor_down()

    def action_cursor_up(self) -> None:
        focused = self.focused
        if isinstance(focused, (RichLog, VerticalScroll)):
            focused.scroll_relative(y=-1, animate=False, immediate=True)
        elif isinstance(focused, DataTable):
            focused.action_cursor_up()
        else:
            self.query_one("#session-list", ListView).action_cursor_up()

    def action_next_match(self) -> None:
        if (
            self.query_one("#detail-tabs", Tabs).active == "terminal-tab"
            and not self.query_one(TerminalPanel).next_match(1)
        ):
            self._set_status_message(t("status.no_terminal_matches", self.language))

    def action_previous_match(self) -> None:
        if (
            self.query_one("#detail-tabs", Tabs).active == "terminal-tab"
            and not self.query_one(TerminalPanel).next_match(-1)
        ):
            self._set_status_message(t("status.no_terminal_matches", self.language))

    async def action_toggle_grouped(self) -> None:
        self.grouped = not self.grouped
        self._set_status_message(
            t("status.view_grouped" if self.grouped else "status.view_flat", self.language)
        )
        await self._rebuild_navigation()

    async def action_toggle_hidden(self) -> None:
        self.show_hidden = not self.show_hidden
        self._update_header()
        self._set_status_message(
            t("status.showing_all" if self.show_hidden else "status.showing_active", self.language)
        )
        await self._rebuild_navigation()

    def action_show_tab(self, name: str) -> None:
        if name == "diagnosis":
            name = "activity"
        if name not in {"activity", "terminal"} or self.screen.has_class("too-small"):
            return
        if self.zoom_mode == "navigation":
            self._set_zoom("")
        opening = self.compact and not self.compact_detail
        self._open_compact_detail()
        tabs = self.query_one("#detail-tabs", Tabs)
        same_tab = tabs.active == f"{name}-tab"
        tabs.active = f"{name}-tab"
        self._activate_detail(name == "terminal")
        if self.compact or name == "terminal":
            self._focus_detail()
        if opening and same_tab:
            self._schedule_detail_reflow()
        self._update_shortcut_footer()

    def _zoom_area(self) -> str:
        focused = self.focused
        if focused is not None and any(
            node.id == "navigation" for node in focused.ancestors_with_self
        ):
            return "navigation"
        return "inspector"

    def _set_zoom(self, mode: str) -> None:
        log = self.query_one("#activity-panel", RichLog)
        self._resize_was_at_end = log.is_vertical_scroll_end
        self._resize_scroll_y = log.scroll_y
        self.zoom_mode = mode
        self.screen.set_class(mode == "navigation", "zoom-navigation")
        self.screen.set_class(mode == "inspector", "zoom-inspector")
        if mode != "navigation":
            self.call_after_refresh(self._reflow_activity_after_resize)
        self.call_later(self._rebuild_navigation)
        self._update_shortcut_footer()

    def action_toggle_zoom(self) -> None:
        if self.compact:
            self._set_status_message(t("status.zoom_already_single", self.language))
            return
        if self.zoom_mode:
            self._set_zoom("")
            self._set_status_message(t("status.zoom_restored", self.language))
            return
        target = self._zoom_area()
        self._set_zoom(target)
        key = "status.zoom_navigation" if target == "navigation" else "status.zoom_inspector"
        self._set_status_message(t(key, self.language))

    def action_toggle_follow(self) -> None:
        if not self.follow:
            active = self.query_one("#detail-tabs", Tabs).active
            target = (
                self.query_one("#terminal-output", TerminalLog)
                if active == "terminal-tab"
                else self.query_one("#activity-panel", RichLog)
            )
            if not target.is_vertical_scroll_end:
                self._set_status_message(t("status.follow_requires_end", self.language))
                return
        self.follow = not self.follow
        self._update_status_line()
        log = self.query_one("#activity-panel", RichLog)
        log.auto_scroll = self.follow
        terminal_log = self.query_one("#terminal-output", TerminalLog)
        terminal_log.auto_scroll = self.follow
        self._show_selected_session()

    def _show_selected_session(self) -> None:
        inspector = self.query_one(SessionInspector)
        if not self.selected_session:
            inspector.show_session(None, None, follow=self.follow)
            return
        instance = next(
            (
                entry
                for entry in self.snapshot.instances
                if entry.instance_id == self.selected_session.instance_id
            ),
            None,
        )
        inspector.show_session(
            self.selected_session,
            instance,
            follow=self.follow,
        )

    async def action_next_anomaly(self) -> None:
        queue = attention_queue(
            item for item in dashboard_sessions(self.snapshot)
            if self.show_hidden or session_is_visible(item)
        )
        if not queue:
            self._set_status_message(t("status.no_pending_sessions", self.language))
            return
        identities = [item.session for item in queue]
        current = self.selected_session.session_identity if self.selected_session else None
        index = (identities.index(current) + 1) % len(identities) if current in identities else 0
        target = f"session:{queue[index].session.storage_key}"
        list_view = self.query_one("#session-list", ListView)
        if not any(
            isinstance(item, NavigationItem) and item.key_value == target
            for item in list_view.children
        ):
            identity = queue[index].session
            instance = next(
                (
                    entry for entry in self.snapshot.instances
                    if entry.instance_identity == identity.instance
                ),
                None,
            )
            if instance is None:
                return
            tree = navigation_tree(instance, self.show_hidden)
            parents = tree.ancestors_of(identity.session_id)
            self.expanded_threads.update(thread_branch_key(instance, parent) for parent in parents)
            root_id = parents[-1] if parents else identity.session_id
            workspace = thread_workspace(instance, tree, root_id, self.grouped, self.language)
            self.collapsed.discard(workspace_group_key(instance.instance_id, workspace))
            search = self.query_one("#search", Input)
            if search.value:
                search.value = ""
            await self._rebuild_navigation()
        for position, item in enumerate(list_view.children):
            if isinstance(item, NavigationItem) and item.key_value == target:
                list_view.index = position
                item.scroll_visible()
                self._select_item(item)
                self.action_show_tab("activity")
                self._set_status_message(
                    t(
                        "status.pending_progress",
                        self.language,
                        index=index + 1,
                        total=len(queue),
                    )
                )
                break

    def _return_to_navigation(self) -> None:
        if self.query_one("#detail-tabs", Tabs).active == "activity-tab":
            self._remember_activity_scroll()
        self.compact_detail = False
        self.screen.remove_class("detail-open")
        listing = self.query_one("#session-list", ListView)
        self.screen.set_focus(listing, scroll_visible=False)
        listing.scroll_to(y=self._navigation_scroll_y, animate=False, immediate=True, force=True)
        self._update_shortcut_footer()

    async def action_back(self) -> None:
        if self.zoom_mode:
            self._set_zoom("")
            self._set_status_message(t("status.zoom_restored", self.language))
            return
        if (
            (not self.compact or self.compact_detail)
            and self.query_one("#detail-tabs", Tabs).active == "terminal-tab"
            and self.query_one(TerminalPanel).back()
        ):
            return
        search = self.query_one("#search", Input)
        if search.has_focus:
            search.value = ""
            search.add_class("settled")
            self.screen.set_focus(self.query_one("#session-list", ListView), scroll_visible=False)
            self._update_shortcut_footer()
            return
        if self.compact and self.compact_detail:
            self._return_to_navigation()

    def action_sample_now(self) -> None:
        if not self.sampling or self._monitor_closing:
            return
        if self.sampling_coordinator.begin_manual(time.monotonic()):
            self._start_sample(full=True)

    def _poll_live_events(self) -> None:
        if not self.sampling or self._monitor_closing:
            return
        full = self.sampling_coordinator.begin_due(time.monotonic())
        if full is not None:
            self._start_sample(full=full)

    def _start_sample(self, *, full: bool) -> None:
        # The coordinator allows one sample in flight. Keep the read-only
        # collector out of the event loop's executor so quitting can finish.
        Thread(
            target=self._sample_worker,
            args=(full, self.snapshot),
            name="codexdeck-sample",
            daemon=True,
        ).start()

    def _sample_worker(self, full: bool, current: MonitorSnapshot) -> None:
        try:
            snapshot = self.engine.sample() if full else self.engine.refresh_events(current)
        except Exception as error:  # UI worker must report rather than tear down terminal state.
            self.post_message(SampleCompleted(None, str(error)))
            return
        self.post_message(SampleCompleted(snapshot))

    def _initial_sample_worker(self) -> None:
        try:
            snapshot = self.engine.prepare_initial_snapshot()
        except Exception as error:
            self.post_message(SampleCompleted(None, str(error)))
            return
        self.post_message(SampleCompleted(snapshot))

    def on_sample_completed(self, event: SampleCompleted) -> None:
        if not self._monitor_closing:
            self._finish_sample(event.snapshot, event.error)

    def _finish_sample(
        self,
        snapshot: MonitorSnapshot | None,
        error: str,
    ) -> None:
        completed_at = time.monotonic()
        self.sampling_coordinator.finish(completed_at, success=not error and snapshot is not None)
        if error:
            self._show_collector_error(error)
        elif snapshot is not None and snapshot is not self.snapshot:
            self._collector_error = ""
            self._apply_snapshot(snapshot)
        else:
            had_error = bool(self._collector_error)
            self._collector_error = ""
            if had_error:
                self._update_status_line()

        if self._initial_preparing:
            self._initial_preparing = False
            self._startup_data_ready = True
            elapsed = completed_at - self._startup_started_at
            if self._startup_animation_complete or elapsed >= self.STARTUP_MIN_DURATION:
                self._dismiss_startup()

    def _show_collector_error(self, message: str) -> None:
        if message == self._collector_error:
            return
        self._collector_error = message
        self._update_status_line()

    def _notify_transitions(self, previous: MonitorSnapshot, current: MonitorSnapshot) -> None:
        if not self.notifications_enabled:
            return
        lang = self.language
        before = {session.key: session for session in dashboard_sessions(previous)}
        for session in dashboard_sessions(current):
            old = before.get(session.key)
            if old is None:
                continue
            title = session_title(session)
            if session.attention_request and not old.attention_request:
                detail = operator_text(
                    session.attention_request.detail or session_status(session, lang),
                    max_cells=160,
                )
                prefix = "Action required" if lang == "en" else "等待你操作"
                self.notify(detail, title=f"{prefix} · {title}", severity="warning")
            elif session.current_failure and not old.current_failure:
                prefix = "Task failed" if lang == "en" else "任务出错"
                self.notify(
                    operator_text(session.current_failure.message, max_cells=160),
                    title=f"{prefix} · {title}",
                    severity="error",
                )
            elif (
                session.silence.state == SilenceState.STALL_SUSPECT
                and old.silence.state != SilenceState.STALL_SUSPECT
            ):
                prefix = "Check session" if lang == "en" else "请查看任务"
                self.notify(
                    t("inspector.notice_stall", lang),
                    title=f"{prefix} · {title}",
                    severity="warning",
                )

    def _apply_snapshot(self, snapshot: MonitorSnapshot) -> None:
        self._notify_transitions(self.snapshot, snapshot)
        self.snapshot = snapshot
        active_workspaces, active_branches = active_group_keys(
            snapshot, self.show_hidden, self.language,
        )
        self.collapsed.intersection_update(active_workspaces)
        self.expanded_threads.intersection_update(active_branches)
        self._update_metrics()
        self._update_status_line()
        self.call_later(self._rebuild_navigation)


def run_textual_tui(
    engine: MonitorEngine, use_color: bool, flat: bool, show_all: bool = False,
) -> MonitorSnapshot:
    """Start Textual and prepare the first snapshot behind the optional brand layer."""
    ensure_wt_truecolor(use_color=use_color)
    preference_file = preferences_path()
    preferences = load_preferences(preference_file)
    if show_all:
        preferences = replace(preferences, show_hidden_sessions=True)
    if preferences.startup_animation:
        snapshot = MonitorSnapshot("", engine.interval, [])
        prepare_on_start = True
    else:
        snapshot = engine.prepare_initial_snapshot()
        prepare_on_start = False
    app = CodexDeckApp(
        engine,
        snapshot,
        use_color=use_color,
        flat=flat,
        preferences=preferences,
        preferences_file=preference_file,
        prepare_on_start=prepare_on_start,
    )
    return app.run() or snapshot
