"""Responsive table columns, toolbar language and command palette."""

from __future__ import annotations

from collections.abc import Callable

from textual.widgets import Button, Checkbox, DataTable, Input, Select, Static

from ..i18n import op_description, op_label
from ..page_help import category_hint

CATEGORIES_ZH = {
    "main": "主会话（含子代理）",
    "all": "全部有效会话（不含空）",
    "archived": "已归档",
    "empty": "空会话（可单独清理）",
    "review": "[诊断] 自动评审",
    "sidechat": "[诊断] 旁聊",
    "ghost": "[诊断] 缺失正文",
    "unindexed": "[诊断] 缺少索引",
    "fork_ancestor": "[诊断] Fork 依赖",
    "other": "[诊断] 其他",
}


CATEGORIES_EN = {
    "main": "Main Threads",
    "all": "All Active (excl. empty)",
    "archived": "Archived",
    "empty": "Empty (clean separately)",
    "review": "[Diag] Reviews",
    "sidechat": "[Diag] Sidechats",
    "ghost": "[Diag] Missing Files",
    "unindexed": "[Diag] Missing Index",
    "fork_ancestor": "[Diag] Fork Ancestors",
    "other": "[Diag] Other",
}


CATEGORIES = CATEGORIES_ZH


OPERATIONS = (
    "delete",
    "prune-subagents",
    "repair-spawn-index",
)


_OPERATION_LABELS = {
    "zh": {
        "delete": "删除选中会话",
        "prune-subagents": "清理选中树的子代理",
        "repair-spawn-index": "修复选中树子代理索引",
    },
    "en": {
        "delete": "Delete selected",
        "prune-subagents": "Prune selected subagents",
        "repair-spawn-index": "Repair subagent index",
    },
}


_OPERATION_DESCRIPTIONS = {
    "zh": {
        "delete": "删除勾选项，未勾选时删除当前行",
        "prune-subagents": "清理选中主会话树下的子代理与附属评审，保留主会话",
        "repair-spawn-index": "补齐选中主会话树的子代理关系与缺失分页历史",
    },
    "en": {
        "delete": "Delete checked rows, or the current row if none are checked",
        "prune-subagents": "Prune subagents & attached reviews under tree; keep root",
        "repair-spawn-index": "Repair subagent links & missing paged history for tree",
    },
}


def _category_options(lang: str) -> list[tuple[str, str]]:
    labels = CATEGORIES_EN if lang == "en" else CATEGORIES_ZH
    return [(title, key) for key, title in labels.items()]


def _operation_options(lang: str) -> list[tuple[str, str]]:
    labels = _OPERATION_LABELS["en" if lang == "en" else "zh"]
    return [(labels.get(key) or op_label(key, lang), key) for key in OPERATIONS]


def _operation_desc(key: str, lang: str) -> str:
    descs = _OPERATION_DESCRIPTIONS["en" if lang == "en" else "zh"]
    return descs.get(key) or op_description(key, lang)


class LibraryChromeMixin:
    """Responsive table columns, toolbar language and command palette."""

    def _layout_width(self) -> int:
        if self.outer_size.width:
            return self.outer_size.width
        if self.size.width:
            return self.size.width
        if self.is_attached and self.app.size.width:
            return self.app.size.width
        return 120

    def _is_wide(self) -> bool:
        return self._layout_width() >= 100

    def _table_inner_width(self) -> int:
        table = self.query_one(DataTable)
        if table.scrollable_content_region.width > 0:
            return max(30, table.scrollable_content_region.width - 1)
        if table.size.width > 0:
            return max(30, table.size.width - 1)
        width = self._layout_width()
        if width >= 100:
            return max(30, ((width - 3) * 3 // 5) - 3)
        return max(30, width - 5)

    def _table_col_spec(self) -> tuple[tuple[str, str, int], ...]:
        avail = self._table_inner_width()
        en = self._lang == "en"
        sel_h = "Sel" if en else "选"
        sess_h = "Session" if en else "会话"
        ws_h = "Workspace" if en else "工作区"
        act_h = "Active" if en else "活动"
        if avail >= 64:
            rem = avail - 32  # 5 cols * 2 pad + (3 + 8 + 11)
            ws_w = max(10, min(20, rem * 2 // 5))
            sess_w = max(14, rem - ws_w)
            return (
                ("sel", sel_h, 3),
                ("session", sess_h, sess_w),
                ("id", "ID", 8),
                ("ws", ws_h, ws_w),
                ("active", act_h, 11),
            )
        if avail >= 48:
            sess_w = max(16, avail - 30)  # 4 cols * 2 pad + (3 + 8 + 11)
            return (
                ("sel", sel_h, 3),
                ("session", sess_h, sess_w),
                ("id", "ID", 8),
                ("active", act_h, 11),
            )
        sess_w = max(14, avail - 17)  # 3 cols * 2 pad + (3 + 8)
        return (
            ("sel", sel_h, 3),
            ("session", sess_h, sess_w),
            ("id", "ID", 8),
        )

    def _ensure_table_columns(self) -> None:
        table = self.query_one(DataTable)
        spec = self._table_col_spec()
        if spec == self._col_spec and table.columns:
            return
        self._col_spec = spec
        table.clear(columns=True)
        for key, title, width in spec:
            table.add_column(title, width=width, key=key)

    def _in_main_tree(self) -> bool:
        return self.query_one("#library-category", Select).value == "main"

    def _is_tight(self) -> bool:
        return self._layout_width() < 72

    def _is_narrow_bar(self) -> bool:
        return self._layout_width() < 96

    def _sync_responsive_classes(self) -> None:
        width = self._layout_width()
        self.set_class(width < 100, "library-compact")
        self.set_class(width < 96, "library-narrow-bar")
        self.set_class(width < 72, "library-tight")
        self.set_class(width < 64, "library-ultra-narrow")

    def _set_button_label(self, selector: str, label: str) -> None:
        button = self.query_one(selector, Button)
        if str(button.label) != label:
            button.label = label
            button.refresh(layout=True)

    def _set_select_options(
        self,
        selector: str,
        options: list[tuple[str, str]],
        value: str,
    ) -> None:
        select = self.query_one(selector, Select)
        with select.prevent(Select.Changed):
            select.set_options(options)
            select.value = value
            prompt = next((label for label, opt_val in options if opt_val == value), None)
            if prompt is not None:
                try:
                    select.query_one("SelectCurrent").update(prompt)
                except Exception:
                    pass

    def apply_language(self, lang: str) -> None:
        self._lang = "en" if lang == "en" else "zh"
        if not self.children:
            return
        en = self._lang == "en"
        tight = self._is_tight()
        list_box = self.query_one("#library-list")
        inspector_box = self.query_one("#library-inspector")
        list_box.border_title = "Sessions" if en else "会话列表"
        inspector_box.border_title = "Inspector" if en else "会话详情"
        list_box.refresh()
        inspector_box.refresh()
        self.query_one("#library-workspace", Input).placeholder = "Workspace /" if en else "工作区 /"

        cat_val = self.query_one("#library-category", Select).value
        cat_key = cat_val if isinstance(cat_val, str) and cat_val else "main"
        self._set_select_options("#library-category", _category_options(self._lang), cat_key)
        self.query_one("#library-category").tooltip = category_hint(cat_key, self._lang)

        home_val = self.query_one("#library-home", Select).value
        home_label = "All Homes" if en else "全部 Home"
        homes = self._library.homes if self._library else []
        valid_home = home_val if isinstance(home_val, str) and home_val in {str(p) for p in homes} else ""
        self._set_select_options(
            "#library-home",
            [(home_label, ""), *((path.name, str(path)) for path in homes)],
            valid_home,
        )

        action_val = self.query_one("#library-action", Select).value
        action_key = action_val if isinstance(action_val, str) and action_val in OPERATIONS else "delete"
        self._set_select_options("#library-action", _operation_options(self._lang), action_key)
        self._action_hint()

        self._set_button_label(
            "#library-select-all",
            ("All" if tight else "All A") if en else ("全选" if tight else "全选 A"),
        )
        self._set_button_label(
            "#library-select-none",
            ("Clr" if tight else "Clear u") if en else ("清空" if tight else "清空 u"),
        )
        self.query_one("#library-select-none", Button).display = bool(self._checked)
        self._set_button_label(
            "#library-refresh",
            "↻" if tight else ("Refresh r" if en else "刷新 r"),
        )
        self._set_button_label("#library-options-btn", "Opts o" if en else "选项 o")
        self._set_button_label(
            "#library-preview",
            ("Preview" if tight else "Preview p") if en else ("预览" if tight else "预览 p"),
        )
        for cb_id, label in (
            ("#library-subagents", "Include subagents" if en else "含子代理"),
            ("#library-this-tree", "Cursor tree only" if en else "仅光标所在树"),
        ):
            cb = self.query_one(cb_id, Checkbox)
            cb.label = label
            cb.refresh(layout=True)

        self.query_one("#library-f4-hint", Static).update(
            "For global category cleanup & sync, use F4 Maintenance"
            if en
            else "按类别全局清理与跨 Home 同步请前往 F4 维护"
        )

        if tight:
            banner_text = (
                "Empty only · 24h protected · Preview first"
                if en
                else "仅空会话 · 24h 保护 · 预览确认后清理"
            )
        else:
            banner_text = (
                "Empty sessions only (no turns) · 24h grace protected · Preview required"
                if en
                else "仅显示无对话回合的空会话 · 默认保护最近 24 小时 · 预览确认后才会清理"
            )
        self.query_one("#empty-banner", Static).update(banner_text)
        self._update_health_toggle_label()
        self._set_button_label(
            "#library-copy-id",
            "ID y" if tight else ("Copy ID y" if en else "复制 ID y"),
        )
        self._set_button_label(
            "#library-copy-resume",
            ("Cmd Y" if en else "恢复 Y") if tight else ("Resume Y" if en else "复制恢复 Y"),
        )
        self._set_button_label("#library-return", "Back Esc" if en else "返回 Esc")
        self._update_empty_preview_label()
        if self._details is None:
            self._reset_detail()

        self._ensure_table_columns()
        self._update_expand_button()
        self._draw()
        if self._details is not None and self._details.key in self._visible:
            self._open_detail(self._details, focus_inspector=False)

    def footer_hints(self, lang: str) -> tuple[tuple[str, str, str], ...]:
        en = lang == "en"
        if self.has_class("empty-only"):
            return (
                ("Space", "Mark" if en else "选中", "space"),
                ("a", "Visible" if en else "可见", "a"),
                ("A", "All" if en else "全选", "A"),
                ("p", "Preview" if en else "预览清理", "p"),
                ("/", "Filter" if en else "筛选", "slash"),
                ("?", "Help" if en else "帮助", "question_mark"),
            )
        if self._in_main_tree():
            return (
                ("Space", "Mark" if en else "选中", "space"),
                ("e", "Branch" if en else "子代理", "e"),
                ("E", "All branches" if en else "全部展开/收起", "E"),
                ("p", "Preview" if en else "预览", "p"),
                ("/", "Filter" if en else "筛选", "slash"),
                ("y", "Copy ID" if en else "复制ID", "y"),
                ("?", "Help" if en else "帮助", "question_mark"),
            )
        return (
            ("Space", "Mark" if en else "选中", "space"),
            ("a", "Visible" if en else "可见", "a"),
            ("p", "Preview" if en else "预览", "p"),
            ("/", "Filter" if en else "筛选", "slash"),
            ("y", "Copy ID" if en else "复制ID", "y"),
            ("?", "Help" if en else "帮助", "question_mark"),
        )

    def palette_commands(self, lang: str) -> list[tuple[str, str, Callable[[], object]]]:
        en = lang == "en"

        def switch_category(cat: str) -> None:
            self.query_one("#library-category", Select).value = cat

        return [
            (
                "Library: Refresh index (r)" if en else "会话库: 刷新索引 (r)",
                "Rescan rollout files and SQLite indexes" if en else "重新扫描正文与 SQLite 索引",
                self.action_refresh_library,
            ),
            (
                "Library: Filter workspace (/)" if en else "会话库: 搜索工作区 (/)",
                "Focus workspace search input" if en else "聚焦工作区筛选输入框",
                self.action_focus_search,
            ),
            (
                "Library: Toggle row selection (Space)" if en else "会话库: 选中/取消当前行 (Space)",
                "Mark or unmark highlighted session" if en else "勾选或取消当前高亮会话",
                self.action_toggle_row,
            ),
            (
                "Library: Select visible (a)" if en else "会话库: 选中可见行 (a)",
                "Mark rows currently visible in viewport" if en else "选中当前视口内可见的会话",
                self.action_select_visible,
            ),
            (
                "Library: Select all matching (A)" if en else "会话库: 选全部匹配 (A)",
                "Mark all sessions matching current filter" if en else "选中当前筛选条件下全部会话",
                self.action_select_all_matching,
            ),
            (
                "Library: Clear selection (u)" if en else "会话库: 清空选择 (u)",
                "Clear all marked sessions" if en else "取消全部勾选",
                self.action_clear_selection,
            ),
            (
                "Library: Toggle branch subagents (e)" if en else "会话库: 展开/收起当前子代理 (e)",
                "Expand or collapse subagents under selected main session"
                if en
                else "展开或收起当前主会话的子代理分支",
                self.action_toggle_branch,
            ),
            (
                "Library: Expand/collapse all subagents (E)" if en else "会话库: 全部展开/收起子代理 (E)",
                "Toggle all subagent branches in main tree" if en else "切换主会话树中全部子代理展开状态",
                self.action_toggle_all_branches,
            ),
            (
                "Library: Preview operation (p)" if en else "会话库: 预览操作 (p)",
                "Open safe preview plan before execution" if en else "打开当前维护或空会话清理安全预览",
                self.action_preview_action,
            ),
            (
                "Library: Copy thread ID (y)" if en else "会话库: 复制会话 ID (y)",
                "Copy full thread UUID to clipboard" if en else "复制完整线程 UUID 到剪贴板",
                self.action_copy_id,
            ),
            (
                "Library: Copy resume command (Y)" if en else "会话库: 复制恢复命令 (Y)",
                "Copy codex-auto resume command" if en else "复制 codex-auto 恢复命令",
                self.action_copy_resume,
            ),
            (
                "Library: View Main Threads" if en else "会话库: 切换至主会话（含子代理）",
                "Show main sessions and grouped subagents" if en else "查看主会话与可折叠子代理树",
                lambda: switch_category("main"),
            ),
            (
                "Library: View Empty Sessions" if en else "会话库: 切换至空会话（可单独清理）",
                "Inspect empty initialization-only sessions (24h protected)"
                if en
                else "查看仅初始化无回合的空会话（24h 保护）",
                lambda: switch_category("empty"),
            ),
        ]
