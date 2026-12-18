"""Responsive table columns, toolbar language and command palette."""

from __future__ import annotations

from textual.widgets import Button, DataTable, Select

from .i18n import op_description, op_label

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
            return max(30, ((width - 2) * 3 // 5) - 3)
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
