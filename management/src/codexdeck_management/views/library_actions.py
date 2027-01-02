"""Library selection, navigation and clipboard actions."""

from __future__ import annotations

from textual.containers import VerticalScroll
from textual.widgets import Button, Checkbox, DataTable, Input, Select

from .. import library_data
from ..library_data import Entry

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
        area = self.query_one("#library-area")
        if "show-details" in area.classes:
            area.remove_class("show-details")
        self.query_one(DataTable).focus()

    def action_focus_search(self) -> None:
        # A delayed first resize must not override an explicit palette search.
        self._pending_table_focus = False
        self.query_one("#library-area").remove_class("show-details")
        self.query_one("#library-workspace", Input).focus()

    def _reading_detail(self) -> bool:
        return self.query_one("#library-area").has_class("show-details") or self.query_one(
            "#library-inspector"
        ).has_focus_within

    def action_cursor_down(self) -> None:
        if self._reading_detail():
            self.query_one("#library-inspector-scroll", VerticalScroll).scroll_down(animate=False)
            return
        self.query_one(DataTable).action_cursor_down()

    def action_cursor_up(self) -> None:
        if self._reading_detail():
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

    def action_copy_resume(self) -> None:
        target = self._copy_target()
        if target is None:
            return
        if target.empty:
            self._status(
                "Empty sessions cannot be resumed."
                if self._lang == "en"
                else "空会话没有可恢复的对话内容。"
            )
            return
        if target.path is None:
            self._status(
                "Rollout body missing; cannot build resume command."
                if self._lang == "en"
                else "缺少会话正文，无法生成恢复命令。"
            )
            return
        if self._details == target and self._command:
            command = self._command
        else:
            home = self._selected_home() or target.home
            _, _, resume = library_data.detail(target, home, lang=self._lang)
            command = resume.split("\n", 1)[0]
        if command:
            self.app.copy_to_clipboard(command)
            self._status("Copied resume command." if self._lang == "en" else "已复制恢复命令。")
        else:
            self._status(
                "No resume command available for this session."
                if self._lang == "en"
                else "当前会话没有可用的恢复命令。"
            )

    def action_toggle_options(self) -> None:
        if self._is_narrow_bar() and not self.has_class("empty-only"):
            self.toggle_class("show-options")

    def _current_root_key(self) -> str | None:
        if not self._current:
            return None
        if self._current.key in self._branch_roots:
            return self._current.key
        return self._parent_by_key.get(self._current.key)

    def action_toggle_branch(self) -> None:
        if not self._in_main_tree():
            return
        root_key = self._current_root_key()
        if not root_key:
            return
        if root_key in self._expanded_roots:
            self._expanded_roots.discard(root_key)
            if self._current and self._current.key != root_key:
                self._current = self._visible.get(root_key, self._current)
        else:
            self._expanded_roots.add(root_key)
        self._draw()

    def action_expand_branch(self) -> None:
        if not self._in_main_tree() or not self._current:
            return
        root_key = self._current_root_key()
        if not root_key:
            return
        if root_key not in self._expanded_roots:
            self._expanded_roots.add(root_key)
            self._draw()
        elif self._current.key == root_key:
            # Move cursor to first child when already expanded.
            idx = self._displayed_keys.index(root_key) if root_key in self._displayed_keys else -1
            if idx >= 0 and idx + 1 < len(self._displayed_keys):
                next_key = self._displayed_keys[idx + 1]
                if self._parent_by_key.get(next_key) == root_key:
                    if self.query_one("#library-area").has_class("show-details"):
                        self.action_show_library()
                    self.query_one(DataTable).move_cursor(row=idx + 1, scroll=True)

    def action_collapse_branch(self) -> None:
        if not self._in_main_tree() or not self._current:
            return
        root_key = self._current_root_key()
        if not root_key:
            return
        if root_key in self._expanded_roots or self._current.key != root_key:
            self._expanded_roots.discard(root_key)
            self._current = self._visible.get(root_key, self._current)
            self._draw()

    def action_toggle_all_branches(self) -> None:
        if not self._in_main_tree() or not self._branch_roots:
            return
        if self._all_branches_expanded():
            self._expanded_roots.clear()
            if self._current and self._current.key in self._parent_by_key:
                parent_key = self._parent_by_key[self._current.key]
                self._current = self._visible.get(parent_key, self._current)
        else:
            self._expanded_roots.update(self._branch_roots)
        self._draw()

    def on_resize(self) -> None:
        self._apply_pending_table_focus()
        old_tight = self.has_class("library-tight")
        self._sync_responsive_classes()
        if not self.has_class("library-narrow-bar"):
            self.remove_class("show-options")
        if self._is_wide():
            self.query_one("#library-area").remove_class("show-details")
            if self._current is not None and not self._details_match(self._current):
                self._schedule_auto_preview(self._current)
        if old_tight != self.has_class("library-tight"):
            self.apply_language(self._lang)
        self.call_after_refresh(self._sync_table_layout)

    def _sync_table_layout(self) -> None:
        if not self.is_mounted:
            return
        if self._table_col_spec() != self._col_spec:
            if self._library is not None:
                self._draw()
            else:
                self._ensure_table_columns()

    def _select_visible(self) -> None:
        table = self.query_one(DataTable)
        count = max(0, table.scrollable_content_region.height - table.header_height)
        start = table.scroll_offset.y
        self._checked.update(self._displayed_keys[start:start + count])
        self._marks()
