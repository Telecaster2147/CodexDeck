"""Session navigation, focus, keyboard actions and live preferences."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from textual import events
from textual.app import App
from textual.timer import Timer

from codexdeck.engine import MonitorEngine
from codexdeck.models import MonitorSnapshot, SessionHealth
from codexdeck.preferences import CodexDeckPreferences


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
