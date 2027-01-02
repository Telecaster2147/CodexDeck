"""Session navigation, focus, keyboard actions and live preferences."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from rich.text import Text
from textual import events
from textual.app import App
from textual.containers import VerticalScroll
from textual.css.query import NoMatches
from textual.timer import Timer
from textual.widgets import ContentSwitcher, DataTable, Input, ListView, RichLog, Tabs

from codexdeck.config import VERSION
from codexdeck.engine import MonitorEngine
from codexdeck.models import MonitorSnapshot, SessionHealth
from codexdeck.preferences import CodexDeckPreferences, save_preferences
from codexdeck.presentation.attention import attention_queue
from codexdeck.presentation.source_location import clipboard_terminal_location
from codexdeck.presentation.tui.controls import ControlsScreen, SettingsScreen
from codexdeck.presentation.tui.i18n import normalize_language, t
from codexdeck.presentation.tui.inspector import SessionInspector
from codexdeck.presentation.tui.navigation import (
    NavigationItem,
    navigation_rows,
    navigation_tree,
    session_is_visible,
    thread_branch_key,
    thread_workspace,
    workspace_group_key,
)
from codexdeck.presentation.tui.terminal_panel import TerminalLog, TerminalPanel
from codexdeck.presentation.tui.thread_tree import dashboard_sessions
from codexdeck.utils import operator_text


class MonitorNavigation(App[MonitorSnapshot]):
    """Session navigation, focus, keyboard actions and live preferences."""

    engine: MonitorEngine
    snapshot: MonitorSnapshot
    preferences: CodexDeckPreferences
    preferences_file: Path | None
    language: str
    grouped: bool
    show_hidden: bool
    startup_animation_enabled: bool
    notifications_enabled: bool
    collapsed: set[str]
    expanded_threads: set[str]
    selected_key: str
    selected_session: SessionHealth | None
    follow: bool
    zoom_mode: str
    compact: bool
    compact_detail: bool
    rebuilding: bool
    navigation_dirty: bool
    _flat_override: bool
    _monitor_closing: bool
    _navigation_scroll_y: float
    _monitor_reflow_timer: Timer | None
    _resize_was_at_end: bool
    _resize_scroll_y: float
    _terminal_reflow_attempts: int
    _activity_tab_was_at_end: bool
    _activity_tab_scroll_y: float
    _activity_tab_reflow_attempts: int
    _header_signature: tuple[object, ...] | None
    _inspector_initialized: bool
    _nav_has_items: bool

    if TYPE_CHECKING:
        def _footer_context(self) -> str: ...
        def _theme_colors(self) -> dict[str, str]: ...
        def _on_language_changed(self) -> None: ...
        def _stop_startup(self) -> None: ...
        def _update_header(self, *, width: int | None = None) -> None: ...
        def _update_shortcut_footer(self, *, width: int | None = None) -> None: ...
        def _update_status_line(self) -> None: ...
        def _set_status_message(self, message: str, duration: float = 3.0) -> None: ...
        def _reflow_activity_after_resize(self) -> None: ...
        def _reflow_terminal_after_layout(self) -> None: ...
        def _reflow_selected_activity(
            self, *, was_at_end: bool | None = None, scroll_y: float | None = None,
        ) -> None: ...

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
        elif event.item.kind == "session":
            if self.zoom_mode == "navigation":
                self._set_zoom("")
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

    def action_row_info(self) -> None:
        """Expose the same bounded text as mouse hover without collecting extra data."""
        item = self.query_one("#session-list", ListView).highlighted_child
        if not isinstance(item, NavigationItem) or not isinstance(item.tooltip, Text):
            self._set_status_message(t("status.no_session_selected", self.language))
            return
        en = self.language == "en"
        rows = [("Title" if en else "标题", item.tooltip.plain)]
        if item.kind == "session" and item.session_key == getattr(self.selected_session, "key", None):
            for selector, label in (
                ("#health-strip", "Status" if en else "状态"),
                ("#session-mode", "Mode" if en else "模式"),
                ("#source-location", "Source" if en else "来源"),
            ):
                tip = self.query_one(selector).tooltip
                if isinstance(tip, Text) and tip.plain:
                    rows.append((label, tip.plain))
        self.push_screen(ControlsScreen(
            version=VERSION,
            language=self.language,
            title=t("app.panel.inspector", self.language),
            subtitle="Snapshot at opening" if en else "显示打开时的信息",
            sections=(("Highlighted row" if en else "高亮行", rows),),
        ))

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

    def action_enter_detail(self) -> None:
        self._focus_detail()

    def action_cursor_down(self) -> None:
        if self.query_one("#detail-tabs", Tabs).has_focus:
            self._focus_detail()
        focused = self.focused
        if isinstance(focused, (RichLog, VerticalScroll)):
            focused.scroll_relative(y=1, animate=False, immediate=True)
        elif isinstance(focused, DataTable):
            focused.action_cursor_down()
        else:
            self.query_one("#session-list", ListView).action_cursor_down()

    def action_cursor_up(self) -> None:
        if self.query_one("#detail-tabs", Tabs).has_focus:
            self._focus_detail()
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
        elif not self.compact and self._zoom_area() == "inspector":
            self.screen.set_focus(self.query_one("#session-list", ListView), scroll_visible=False)
