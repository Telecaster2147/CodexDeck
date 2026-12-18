"""Library selection, navigation and clipboard actions."""

from __future__ import annotations

from textual.containers import VerticalScroll
from textual.widgets import Button, Checkbox, DataTable, Input, Select

from .library_data import Entry

_INPUT_SAFE_ACTIONS = {"show_library"}


_NON_TABLE_PASS_ACTIONS = {"toggle_row"}


class LibraryActionsMixin:
    """Library selection, navigation and clipboard actions."""

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        focused = self.app.focused
        if isinstance(focused, Input) and action not in _INPUT_SAFE_ACTIONS:
            return False
        if action in _NON_TABLE_PASS_ACTIONS and isinstance(focused, (Button, Checkbox, Select)):
            return False
        if action == "show_library" and self.is_mounted:
            area = self.query_one("#library-area")
            if focused is self.query_one(DataTable) and not area.has_class("show-details"):
                return False
        return True

    def action_show_library(self) -> None:
        focused = self.app.focused
        area = self.query_one("#library-area")
        if isinstance(focused, Input):
            self.query_one(DataTable).focus()
            return
        if "show-details" in area.classes:
            area.remove_class("show-details")
        self.query_one(DataTable).focus()

    def action_focus_search(self) -> None:
        self.query_one("#library-workspace", Input).focus()

    def action_cursor_down(self) -> None:
        if self.app.focused is self.query_one("#library-inspector-scroll"):
            self.query_one("#library-inspector-scroll", VerticalScroll).scroll_down(animate=False)
            return
        self.query_one(DataTable).action_cursor_down()

    def action_cursor_up(self) -> None:
        if self.app.focused is self.query_one("#library-inspector-scroll"):
            self.query_one("#library-inspector-scroll", VerticalScroll).scroll_up(animate=False)
            return
        self.query_one(DataTable).action_cursor_up()

    def action_toggle_row(self) -> None:
        if not self._refresh_filters() and self._current:
            self._checked.symmetric_difference_update({self._current.key})
            self._marks()

    def action_select_visible(self) -> None:
        if not self._refresh_filters():
            self._select_visible()

    def action_select_all_matching(self) -> None:
        self._refresh_filters()
        self._checked = set(self._visible)
        self._marks()

    def action_clear_selection(self) -> None:
        self._checked.clear()
        self._marks()

    def action_refresh_library(self) -> None:
        self._load()

    def action_preview_action(self) -> None:
        self._preview()

    def _copy_target(self) -> Entry | None:
        if self.is_mounted and self.query_one("#library-area").has_class("show-details"):
            return self._details or self._current
        return self._current

    def action_copy_id(self) -> None:
        target = self._copy_target()
        if target is None:
            return
        self.app.copy_to_clipboard(target.thread)
        self._status("Copied thread ID." if self._lang == "en" else "已复制会话 ID。")
