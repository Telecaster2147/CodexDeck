"""Responsive table columns, toolbar language and command palette."""

from __future__ import annotations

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
