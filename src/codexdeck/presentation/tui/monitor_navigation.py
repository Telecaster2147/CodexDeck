"""Session navigation, focus, keyboard actions and live preferences."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from textual import events
from textual.app import App
from textual.css.query import NoMatches
from textual.timer import Timer
from textual.widgets import Input, ListView

from codexdeck.engine import MonitorEngine
from codexdeck.models import MonitorSnapshot, SessionHealth
from codexdeck.preferences import CodexDeckPreferences
from codexdeck.presentation.tui.inspector import SessionInspector
from codexdeck.presentation.tui.navigation import NavigationItem, navigation_rows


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
