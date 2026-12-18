"""F3 shared and independent Codex session library."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping
from pathlib import Path

from codexdeck.presentation.tui.theme import state_colors
from rich.cells import cell_len
from rich.text import Text
from textual import events, on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, Vertical, VerticalScroll
from textual.timer import Timer
from textual.widgets import Button, Checkbox, DataTable, Input, Select, Static

from . import library_data, maintenance_backend
from .i18n import MAINT, op_description, op_label
from .library_data import Entry, Library, entry_display_name
from .maintenance import present_plans
from .page_help import category_hint
from .panel_common import MarkedCheckbox
from .sessions import fmt_size, fmt_ts
from .tasks import submit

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

_INPUT_SAFE_ACTIONS = {"show_library"}
_NON_TABLE_PASS_ACTIONS = {"toggle_row"}
_SAFE_OPERATIONS = frozenset({"repair-spawn-index"})
_DANGER_OPERATIONS = frozenset({"delete"})


def _category_options(lang: str) -> list[tuple[str, str]]:
    labels = CATEGORIES_EN if lang == "en" else CATEGORIES_ZH
    return [(title, key) for key, title in labels.items()]


def _operation_options(lang: str) -> list[tuple[str, str]]:
    labels = _OPERATION_LABELS["en" if lang == "en" else "zh"]
    return [(labels.get(key) or op_label(key, lang), key) for key in OPERATIONS]


def _operation_desc(key: str, lang: str) -> str:
    descs = _OPERATION_DESCRIPTIONS["en" if lang == "en" else "zh"]
    return descs.get(key) or op_description(key, lang)


def _tree_branches(entries: list[Entry]) -> list[tuple[Entry, list[tuple[Entry, int]]]]:
    """Group subagent descendants under each main session root via DFS."""
    children: dict[str, list[Entry]] = defaultdict(list)
    for entry in entries:
        if entry.category == "subagent" and entry.record:
            for parent in entry.record.parent_ids:
                children[parent].append(entry)

    branches: list[tuple[Entry, list[tuple[Entry, int]]]] = []
    visited: set[str] = set()
    for root in (item for item in entries if item.category == "main"):
        if root.key in visited:
            continue
        descendants: list[tuple[Entry, int]] = []
        stack = [(root, 0)]
        while stack:
            entry, depth = stack.pop()
            if entry.key in visited:
                continue
            visited.add(entry.key)
            if depth > 0:
                descendants.append((entry, depth))
            stack.extend(
                (child, depth + 1)
                for child in reversed(children[entry.thread])
                if child.copies.keys() & entry.copies.keys()
            )
        branches.append((root, descendants))
    return branches


def _tree(entries: list[Entry]) -> list[tuple[Entry, int]]:
    result: list[tuple[Entry, int]] = []
    for root, descendants in _tree_branches(entries):
        result.append((root, 0))
        result.extend(descendants)
    return result


def _tree_prefixes(shown_desc: list[tuple[Entry, int]]) -> list[str]:
    """Compute per-parent tree connector prefixes with ancestor continuation bars."""
    prefixes: list[str] = []
    next_levels: list[int] = []
    siblings: set[int] = set()
    for _, depth in reversed(shown_desc):
        if depth <= 0:
            prefixes.append("")
        else:
            parts = ["│ " if level in siblings else "  " for level in range(1, depth)]
            parts.append("├─ " if depth in siblings else "└─ ")
            prefixes.append("".join(parts))
        while next_levels and next_levels[-1] > depth:
            siblings.remove(next_levels.pop())
        if depth not in siblings:
            next_levels.append(depth)
            siblings.add(depth)
    prefixes.reverse()
    return prefixes


def _unique_prefix(entry: Entry, entries: list[Entry], home: Path) -> str:
    others = {item.thread for item in entries if item.thread != entry.thread and home in item.copies}
    length = next(
        (
            count
            for count in range(8, len(entry.thread) + 1)
            if not any(other.startswith(entry.thread[:count]) for other in others)
        ),
        len(entry.thread),
    )
    return entry.thread[:length]


def _truncate_cells(text: str, max_cells: int, *, middle: bool = False) -> str:
    if max_cells <= 0:
        return ""
    if cell_len(text) <= max_cells:
        return text
    if max_cells == 1:
        return "…"
    if not middle:
        out = []
        used = 0
        for ch in text:
            w = cell_len(ch)
            if used + w > max_cells - 1:
                break
            out.append(ch)
            used += w
        return "".join(out) + "…"
    # Middle truncation keeps the path basename visible when space is tight.
    budget = max_cells - 1
    head_budget = max(1, budget // 3)
    tail_budget = max(1, budget - head_budget)
    head = []
    used = 0
    for ch in text:
        w = cell_len(ch)
        if used + w > head_budget:
            break
        head.append(ch)
        used += w
    tail = []
    used = 0
    for ch in reversed(text):
        w = cell_len(ch)
        if used + w > tail_budget:
            break
        tail.append(ch)
        used += w
    return "".join(head) + "…" + "".join(reversed(tail))


def _compact_ts(ts: int) -> str:
    raw = fmt_ts(ts)
    return raw[5:16] if len(raw) >= 16 else raw


def _subagent_badge(count: int, expanded: bool, lang: str, *, compact: bool) -> str:
    prefix = "" if expanded else "+"
    if compact:
        return f"({prefix}{count})"
    if lang == "en":
        noun = "subagent" if count == 1 else "subagents"
        return f"({prefix}{count} {noun})"
    return f"({prefix}{count} 子代理)"


class LibraryTable(DataTable):
    """DataTable that uses left/right arrows for main-tree subagent branches."""

    def _page(self) -> LibraryPage | None:
        node = self.parent
        while node is not None:
            if isinstance(node, LibraryPage):
                return node
            node = node.parent
        return None

    def on_click(self, event: events.Click) -> None:
        meta = event.style.meta
        row = meta.get("row")
        col = meta.get("column")
        if event.button != 1 or not isinstance(row, int) or not 0 <= row < self.row_count:
            return
        page = self._page()
        if page is None:
            return
        key = self.ordered_rows[row].key.value
        if key not in page._visible:
            return
        if col == 0:
            event.prevent_default()
            event.stop()
            self.focus()
            self.move_cursor(row=row, scroll=False)
            page._current = page._visible[key]
            page.action_toggle_row()
            return
        if col != 1 or not page._in_main_tree() or key not in page._branch_roots:
            return
        event.prevent_default()
        event.stop()
        self.focus()
        page._current = page._visible[key]
        page.action_toggle_branch()

    def on_resize(self) -> None:
        page = self._page()
        if page is not None:
            page.call_after_refresh(page._sync_table_layout)

    def action_cursor_right(self) -> None:
        page = self._page()
        if page is not None and page._in_main_tree():
            page.action_expand_branch()
            return
        super().action_cursor_right()

    def action_cursor_left(self) -> None:
        page = self._page()
        if page is not None and page._in_main_tree():
            page.action_collapse_branch()
            return
        super().action_cursor_left()


class LibraryPage(Container):
    CSS_PATH = "library.tcss"
    BINDINGS = [
        Binding("escape", "show_library", "会话列表", show=False),
        Binding("space", "toggle_row", "选中当前行", show=False),
        Binding("ctrl+space", "toggle_row", "选中当前行", show=False),
        Binding("j", "cursor_down", "下一行", show=False),
        Binding("k", "cursor_up", "上一行", show=False),
        Binding("slash", "focus_search", "搜索工作区", show=False),
        Binding("e", "toggle_branch", "展开/收起子代理", show=False),
        Binding("E", "toggle_all_branches", "全部展开/收起子代理", show=False),
        Binding("right", "expand_branch", "展开子代理", show=False),
        Binding("left", "collapse_branch", "收起子代理", show=False),
        Binding("a", "select_visible", "选中可见", show=False),
        Binding("A", "select_all_matching", "选全部匹配", show=False),
        Binding("u", "clear_selection", "清空选择", show=False),
        Binding("r", "refresh_library", "刷新", show=False),
        Binding("p", "preview_action", "预览操作", show=False),
        Binding("y", "copy_id", "复制 ID", show=False),
        Binding("Y", "copy_resume", "复制恢复命令", show=False),
        Binding("o", "toggle_options", "选项", show=False),
    ]

    def __init__(self) -> None:
        super().__init__(id="deck-library")
        self._lang = "zh"
        self._library: Library | None = None
        self._visible: dict[str, Entry] = {}
        self._displayed_keys: list[str] = []
        self._displayed_key_set: set[str] = set()
        self._rendered_checked: set[str] = set()
        self._drawn_filters: tuple[Path | None, str, str] | None = None
        self._filter_refresh_pending = False
        self._checked: set[str] = set()
        self._expanded_roots: set[str] = set()
        self._branch_roots: set[str] = set()
        self._parent_by_key: dict[str, str] = {}
        self._current: Entry | None = None
        self._command = ""
        self._details: Entry | None = None
        self._details_lang = ""
        self._detail_summary = ""
        self._detail_suggestion = ""
        self._in_flight: tuple[str, str, int] | None = None
        self._preview_timer: Timer | None = None
        self._preview_seq = 0
        self._base_summary = ""
        self._col_spec: tuple[tuple[str, str, int], ...] = ()
        self._status_is_error = False
        self._pending_table_focus = False

    def compose(self) -> ComposeResult:
        with Horizontal(id="library-header"):
            yield Static("会话库", id="library-summary")
            yield Button("全选 A", id="library-select-all")
            yield Button("清空 u", id="library-select-none")
        with Horizontal(id="library-filters"):
            yield Input(placeholder="工作区 /", compact=True, id="library-workspace")
            yield Select(
                _category_options("zh"),
                value="main",
                allow_blank=False,
                compact=True,
                id="library-category",
            )
            yield Select([("全部 Home", "")], value="", allow_blank=False, compact=True, id="library-home")
            yield Button("展开子代理 E", id="library-expand-toggle")
            yield Button("刷新 r", id="library-refresh")
        with Horizontal(id="library-area"):
            with Vertical(id="library-list"):
                yield LibraryTable(
                    id="library-table",
                    cursor_type="row",
                    cursor_foreground_priority="renderable",
                )
                yield Static("", id="library-empty-state", markup=False)
            with Vertical(id="library-inspector"):
                with VerticalScroll(id="library-inspector-scroll"):
                    yield Static("移动光标自动预览，或按 Enter 查看详情。", id="library-detail")
                    yield Static("", id="library-health")
                    yield Static("", id="library-resume")
                with Vertical(id="library-inspector-actions"):
                    yield Button("▸ 各 Home 同步状态", id="library-health-toggle", disabled=True)
                    with Horizontal(id="library-copy-actions"):
                        yield Button("复制 ID y", id="library-copy-id", disabled=True)
                        yield Button("复制恢复 Y", id="library-copy-resume", disabled=True)
                        yield Button("返回 Esc", id="library-return")
        yield Static("", id="library-action-hint", markup=False)
        with Vertical(id="library-action-bar"):
            with Horizontal(id="library-actions"):
                yield Select(
                    _operation_options("zh"),
                    value="delete",
                    allow_blank=False,
                    compact=True,
                    id="library-action",
                )
                yield Button("选项 o", id="library-options-btn")
                yield Button("预览 p", id="library-preview", variant="primary")
            with Horizontal(id="library-options"):
                yield MarkedCheckbox("含子代理", compact=True, id="library-subagents")
                yield MarkedCheckbox("仅当前选中树", compact=True, id="library-this-tree", value=True)
            with Horizontal(id="empty-bar"):
                yield Static(
                    "仅显示无对话回合的空会话 · 默认保护最近 24 小时 · 预览确认后才会清理",
                    id="empty-banner",
                )
                yield Button("预览清理空会话 p · 全部匹配", id="empty-preview", variant="primary")
        yield Static("按类别全局清理与跨 Home 同步请前往 F4 维护", id="library-f4-hint", markup=False)
        yield Static("", id="library-status")

    def _apply_pending_table_focus(self) -> None:
        if not self._pending_table_focus or not self.is_mounted or not self.display:
            return
        table = self.query_one("#library-table", DataTable)
        if not table.is_on_screen:
            return
        self._pending_table_focus = False
        last_focus = getattr(self.app, "last_focus", None)
        if isinstance(last_focus, dict):
            last_focus[3] = table
        table.focus()

    def _ensure_initial_table_focus(self, *, focus_now: bool = False) -> None:
        if not self.children:
            return
        table = self.query_one("#library-table", DataTable)
        last_focus = getattr(self.app, "last_focus", None)
        if isinstance(last_focus, dict):
            prev = last_focus.get(3)
            if prev is None or not prev.is_mounted or prev.disabled or not prev.is_on_screen:
                last_focus[3] = table
                self._pending_table_focus = True
                if table.is_on_screen:
                    self._apply_pending_table_focus()
                else:
                    self.call_after_refresh(self._apply_pending_table_focus)
        elif focus_now:
            table.focus()

    def on_mount(self) -> None:
        self._lang = "en" if getattr(self.app, "language", "zh") == "en" else "zh"
        self._sync_responsive_classes()
        self._ensure_table_columns()
        self.apply_language(self._lang)
        self._ensure_initial_table_focus(focus_now=True)
        self.watch(self.app, "theme", self._on_theme_changed, init=False)

    def _on_theme_changed(self, _theme: str) -> None:
        if not self.is_mounted:
            return
        if self._library is not None:
            self._draw()
        if self._details is not None and self._details.key in self._visible:
            self._render_detail_body()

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
            ("#library-this-tree", "Selected tree only" if en else "仅当前选中树"),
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
                ("p", "Prune" if en else "预览清理", "p"),
                ("/", "Filter" if en else "筛选", "slash"),
                ("?", "Help" if en else "帮助", "question_mark"),
            )
        if self._in_main_tree():
            return (
                ("Space", "Mark" if en else "选中", "space"),
                ("e", "Branch" if en else "子代理", "e"),
                ("E", "All" if en else "全展开", "E"),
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

    def refresh_page(self) -> None:
        self._ensure_initial_table_focus()
        if self._library is None:
            self._load()

    def _status(self, message: str, *, error: bool = False) -> None:
        self._status_is_error = bool(error and message)
        self.query_one("#library-status", Static).update(Text(message))

    def _load(self) -> None:
        title = "Scan library" if self._lang == "en" else "读取会话库"
        loading = "Reading session index..." if self._lang == "en" else "正在读取会话索引。"
        if submit(
            self,
            title,
            self._scan,
            self._loaded,
            failed=lambda msg: self._status(msg, error=True),
            cancellable=True,
            lane="read",
        ):
            self._status(loading)
        else:
            self._status(MAINT[self._lang]["task_busy"])

    @staticmethod
    def _scan(task) -> Library:
        maintenance_backend.check_read_contention(allow_quota=True)
        result = library_data.read_library()
        task.checkpoint()
        return result

    def _loaded(self, library: Library) -> None:
        self._library = library
        valid_keys = {item.key for item in library.entries}
        self._checked.intersection_update(valid_keys)
        self._expanded_roots.intersection_update(valid_keys)
        self._details = None
        self._details_lang = ""
        self._detail_summary = ""
        self._detail_suggestion = ""
        self._in_flight = None
        self._command = ""
        self._reset_detail()
        old = self.query_one("#library-home", Select).value
        all_label = "All Homes" if self._lang == "en" else "全部 Home"
        valid_home = old if isinstance(old, str) and old in {str(path) for path in library.homes} else ""
        self._set_select_options(
            "#library-home",
            [(all_label, ""), *((path.name, str(path)) for path in library.homes)],
            valid_home,
        )
        self._action_hint()
        self._draw()
        self.call_after_refresh(self._sync_table_layout)
        if str(self.query_one("#library-status", Static).content) in {
            "正在读取会话索引。",
            "Reading session index...",
        }:
            self._status("")

    def _update_health_toggle_label(self) -> None:
        if not self.children:
            return
        expanded = bool(self.query_one("#library-health", Static).display)
        arrow = "▾" if expanded else "▸"
        en = self._lang == "en"
        if self._is_tight():
            text = "Sync" if en else "同步"
        else:
            text = "Per-Home Sync Status" if en else "各 Home 同步状态"
        self._set_button_label("#library-health-toggle", f"{arrow} {text}")
        self.query_one("#library-health-toggle", Button).set_class(expanded, "health-open")

    def _reset_detail(self, empty_reason: str | None = None) -> None:
        if empty_reason is not None:
            hint = empty_reason
        else:
            hint = (
                "Move cursor to auto-preview (wide) or press Enter for details."
                if self._lang == "en"
                else "移动光标自动预览，或按 Enter 查看详情。"
            )
        self._detail_summary = ""
        self._detail_suggestion = ""
        self.query_one("#library-detail", Static).update(Text(hint))
        self.query_one("#library-health", Static).display = False
        self._update_health_toggle_label()
        resume = self.query_one("#library-resume", Static)
        resume.update("")
        resume.display = False
        for name in ("copy-id", "copy-resume", "health-toggle"):
            self.query_one(f"#library-{name}", Button).disabled = True

    def _selected_home(self) -> Path | None:
        value = self.query_one("#library-home", Select).value
        return Path(value) if isinstance(value, str) and value else None

    def _all_branches_expanded(self) -> bool:
        return bool(self._branch_roots) and self._branch_roots.issubset(self._expanded_roots)

    def _update_expand_button(self) -> None:
        if not self.children:
            return
        btn = self.query_one("#library-expand-toggle", Button)
        in_main = self._in_main_tree()
        has_branches = bool(self._branch_roots)
        btn.disabled = not (in_main and has_branches)
        btn.display = in_main and has_branches
        expanded = self._all_branches_expanded()
        tight = self._is_tight()
        en = self._lang == "en"
        if tight:
            if expanded:
                label = "-Sub" if en else "-子"
            else:
                label = "+Sub" if en else "+子"
        elif expanded:
            label = "Collapse E" if en else "收起子代理 E"
        else:
            label = "Expand E" if en else "展开子代理 E"
        self._set_button_label("#library-expand-toggle", label)

    def _update_summary_text(self) -> None:
        if not self.children:
            return
        selected_count = len(self._checked)
        self.query_one("#library-select-none", Button).display = bool(selected_count)
        if selected_count:
            prefix = f"{selected_count} sel · " if self._lang == "en" else f"已选 {selected_count} · "
        else:
            prefix = ""
        self.query_one("#library-summary", Static).update(prefix + self._base_summary)

    def _cancel_auto_preview(self) -> None:
        if self._preview_timer is not None:
            self._preview_timer.stop()
            self._preview_timer = None

    def _schedule_auto_preview(self, item: Entry | None) -> None:
        self._cancel_auto_preview()
        if item is None or not self._is_wide():
            return
        self._preview_seq += 1
        seq = self._preview_seq
        self._preview_timer = self.set_timer(0.15, lambda: self._run_auto_preview(seq, item))

    def _details_match(self, item: Entry | None) -> bool:
        return item is not None and self._details == item and self._details_lang == self._lang

    def _run_auto_preview(self, seq: int, item: Entry) -> None:
        self._preview_timer = None
        if not self.is_mounted or seq != self._preview_seq:
            return
        if not self._is_wide() or self._current != item or item.key not in self._visible:
            return
        if self._details_match(item):
            return
        self._open_detail(item, seq=seq, focus_inspector=False)

    def _table_colors(self) -> Mapping[str, str]:
        try:
            theme = self.app.current_theme
            return state_colors(theme.dark, theme.name)
        except Exception:
            return state_colors(True)

    @staticmethod
    def _row_mark(checked: bool, info_color: str) -> Text:
        return Text("[x]", style=f"bold {info_color}") if checked else Text("[ ]", style="dim")

    def _empty_state_message(self, all_in_home: list[Entry], cat_has_any: bool, category: str, workspace: str) -> str:
        en = self._lang == "en"
        if not all_in_home or (category in {"main", "all"} and not cat_has_any and not workspace):
            return (
                "No sessions in current scope. Run codex or codex-auto in a terminal and conversations will appear here."
                if en
                else "当前范围暂无会话。在终端运行 codex 或 codex-auto 后，历史对话会出现在这里。"
            )
        if workspace and cat_has_any:
            return (
                "No matching sessions. Press / to edit or clear workspace filter."
                if en
                else "没有匹配的会话。按 / 修改或清空工作区筛选。"
            )
        if category == "empty":
            return (
                "No empty sessions in current Home scope."
                if en
                else "当前 Home 范围内没有空会话。"
            )
        labels = CATEGORIES_EN if en else CATEGORIES_ZH
        cat_label = labels.get(category, category)
        return (
            f"No sessions in '{cat_label}'."
            if en
            else f"「{cat_label}」分类下暂无会话。"
        )

    def _filter_scope(self) -> tuple[Path | None, str, str]:
        category = self.query_one("#library-category", Select).value
        cat_key = category if isinstance(category, str) and category else "main"
        workspace = self.query_one("#library-workspace", Input).value.strip().casefold()
        return self._selected_home(), cat_key, workspace

    def _draw(self) -> None:
        if self._library is None:
            return
        table = self.query_one(DataTable)
        target_key = self._current.key if self._current else None
        self._drawn_filters = self._filter_scope()
        home, cat_key, workspace = self._drawn_filters
        all_in_home = [
            item
            for item in self._library.entries
            if home is None or home in item.file_homes or home in item.copies
        ]
        empty = cat_key == "empty"
        self.set_class(empty, "empty-only")
        entries = [item for item in all_in_home if (item.category == "empty") == empty]

        visible_items: dict[str, Entry] = {}
        display_rows: list[tuple[Entry, int, int, bool, str]] = []
        # tuple: (entry, depth, subagent_count, expanded, tree_prefix)
        self._branch_roots = set()
        self._parent_by_key = {}
        cat_has_any = False

        if cat_key == "main":
            branches = _tree_branches(entries)
            cat_has_any = bool(branches)
            for root, descendants in branches:
                root_match = not workspace or workspace in root.workspace.casefold()
                matched_desc = (
                    [(d, depth) for d, depth in descendants if workspace in d.workspace.casefold()]
                    if workspace
                    else descendants
                )
                if workspace and not root_match and not matched_desc:
                    continue
                shown_desc = matched_desc if (workspace and matched_desc) else descendants
                auto_expand = bool(workspace and matched_desc)
                is_expanded = bool(shown_desc) and (auto_expand or root.key in self._expanded_roots)

                visible_items[root.key] = root
                for child, _ in shown_desc:
                    visible_items[child.key] = child
                    self._parent_by_key[child.key] = root.key
                if shown_desc:
                    self._branch_roots.add(root.key)

                display_rows.append((root, 0, len(shown_desc), is_expanded, ""))
                if is_expanded:
                    prefixes = _tree_prefixes(shown_desc)
                    for (child, depth), tree_prefix in zip(shown_desc, prefixes):
                        display_rows.append((child, depth, 0, False, tree_prefix))
        else:
            in_category = [
                entry
                for entry in entries
                if cat_key == "all" or entry.category == cat_key
            ]
            cat_has_any = bool(in_category)
            flat = [
                entry
                for entry in in_category
                if not workspace or workspace in entry.workspace.casefold()
            ]
            for entry in flat:
                visible_items[entry.key] = entry
                display_rows.append((entry, 0, 0, False, ""))

        self._visible = visible_items
        self._displayed_keys = [item.key for item, *_ in display_rows]
        self._displayed_key_set = set(self._displayed_keys)
        self._checked.intersection_update(self._visible)

        empty_reason = (
            self._empty_state_message(all_in_home, cat_has_any, cat_key, workspace)
            if not display_rows
            else None
        )
        empty_node = self.query_one("#library-empty-state", Static)
        if empty_reason is not None:
            empty_node.update(Text(empty_reason))
            empty_node.display = True
        else:
            empty_node.update("")
            empty_node.display = False

        if not display_rows or (self._details and self._details.key not in self._visible):
            self._details = None
            self._details_lang = ""
            self._command = ""
            self._reset_detail("" if not display_rows else None)
            self.query_one("#library-area").remove_class("show-details")
        elif self._details is None:
            self._reset_detail()

        if empty_reason is not None and not self._status_is_error:
            self._status("")

        en = self._lang == "en"
        tight = self._is_tight()
        if empty:
            size = sum(item.size for item in self._visible.values())
            if tight:
                self._base_summary = (
                    f"Empty {len(self._visible)} · {fmt_size(size)}"
                    if en
                    else f"空会话 {len(self._visible)} · {fmt_size(size)}"
                )
            else:
                self._base_summary = (
                    f"Empty {len(self._visible)} · {fmt_size(size)} · 24h protected"
                    if en
                    else f"空会话 {len(self._visible)} · {fmt_size(size)} · 保留最近 24 小时"
                )
        else:
            counts = {
                key: sum(entry.category == key for entry in entries)
                for key in ("main", "archived", "subagent")
            }
            total_bytes = sum(i.size for i in entries)
            if tight:
                self._base_summary = (
                    f"M {counts['main']} · A {counts['archived']} · S {counts['subagent']} · {fmt_size(total_bytes)}"
                    if en
                    else f"主 {counts['main']} · 归 {counts['archived']} · 子 {counts['subagent']} · {fmt_size(total_bytes)}"
                )
            else:
                self._base_summary = (
                    f"Main {counts['main']} · Arch {counts['archived']} · "
                    f"Sub {counts['subagent']} · {fmt_size(total_bytes)}"
                    if en
                    else f"主会话 {counts['main']} · 归档 {counts['archived']} · "
                    f"子代理 {counts['subagent']} · {fmt_size(total_bytes)}"
                )

        self._update_expand_button()
        self._update_summary_text()

        # If previously focused row was a collapsed subagent, land on its parent root.
        if target_key and target_key not in self._displayed_keys:
            parent_key = self._parent_by_key.get(target_key)
            if parent_key and parent_key in self._displayed_keys:
                target_key = parent_key

        colors = self._table_colors()
        self._ensure_table_columns()
        col_widths = {key: width for key, _, width in self._col_spec}
        sess_w = col_widths["session"]
        ws_w = col_widths.get("ws")
        has_active = "active" in col_widths
        compact_badge = tight or sess_w < 32
        cursor_row = 0
        with table.prevent(DataTable.RowHighlighted):
            table.clear()
            for row_idx, (item, depth, sub_count, expanded, tree_prefix) in enumerate(display_rows):
                name = entry_display_name(item, self._lang)
                prefix = ""
                prefix_style = ""
                badge = ""
                if depth > 0:
                    prefix = tree_prefix
                    prefix_style = "dim"
                elif sub_count > 0:
                    prefix = "▼ " if expanded else "▶ "
                    prefix_style = "bold"
                    badge = " " + _subagent_badge(
                        sub_count, expanded, self._lang, compact=compact_badge
                    )
                warn = " !" if (item.missing or item.conflict) else ""
                overhead = cell_len(prefix) + cell_len(badge) + cell_len(warn)
                if overhead >= sess_w and badge:
                    badge = ""
                    overhead = cell_len(prefix) + cell_len(warn)
                if overhead >= sess_w and prefix:
                    prefix = _truncate_cells(prefix, max(0, sess_w - cell_len(warn) - 1))
                    overhead = cell_len(prefix) + cell_len(warn)
                name_budget = max(1, sess_w - overhead)
                cell = Text()
                if prefix:
                    cell.append(prefix, style=prefix_style)
                cell.append(_truncate_cells(name, name_budget))
                if badge:
                    cell.append(badge, style="dim")
                if warn:
                    cell.append(warn, style=f"bold {colors['warning']}")

                mark = self._row_mark(item.key in self._checked, colors["info"])
                row_cells: list[Text | str] = [mark, cell, item.thread[:8]]
                if ws_w is not None:
                    row_cells.append(Text(_truncate_cells(item.workspace, ws_w, middle=True)))
                if has_active:
                    row_cells.append(_compact_ts(item.record.updated_at) if item.record else "—")
                table.add_row(*row_cells, key=item.key)
                if item.key == target_key:
                    cursor_row = row_idx

            if display_rows:
                table.move_cursor(row=cursor_row, scroll=False)
                self._current = display_rows[cursor_row][0]
            else:
                self._current = None

        self._rendered_checked = self._checked.copy()
        self._marks()
        if self._is_wide() and self._current is not None and not self._details_match(self._current):
            self._schedule_auto_preview(self._current)

    def _update_empty_preview_label(self) -> None:
        if not self.children:
            return
        en = self._lang == "en"
        tight = self._is_tight()
        if self._checked:
            if en:
                label = f"{len(self._checked)} sel" if tight else f"{len(self._checked)} selected"
            else:
                label = f"已选 {len(self._checked)} 条"
        elif tight:
            label = "All" if en else "全部"
        else:
            label = "All matching" if en else "全部匹配"
        if tight:
            prefix = "Prune Empty p" if en else "预览清理 p"
        else:
            prefix = "Preview Prune p" if en else "预览清理空会话 p"
        self._set_button_label("#empty-preview", f"{prefix} · {label}")

    def _marks(self) -> None:
        self._update_summary_text()
        if self.has_class("empty-only"):
            self._update_empty_preview_label()
        table = self.query_one(DataTable)
        column = next(iter(table.columns), None)
        if column is not None:
            info_color = self._table_colors()["info"]
            changed = (self._checked ^ self._rendered_checked) & self._displayed_key_set
            for key in changed:
                mark = self._row_mark(key in self._checked, info_color)
                table.update_cell(key, column, mark)
            self._rendered_checked = self._checked.copy()

    @on(Select.Changed, "#library-action")
    @on(Select.Changed, "#library-home")
    @on(Checkbox.Changed, "#library-this-tree")
    def _action_hint(self) -> None:
        op = self.query_one("#library-action", Select).value
        if not isinstance(op, str) or op not in OPERATIONS:
            return
        tree = op in {"prune-subagents", "repair-spawn-index"}
        options = {
            "library-subagents": op == "delete",
            "library-this-tree": tree,
        }
        for key, enabled in options.items():
            self.query_one(f"#{key}", Checkbox).display = enabled
        self.query_one("#library-options-btn", Button).disabled = not any(options.values())
        en = self._lang == "en"
        tight = self._is_tight()
        selected = self._selected_home() is not None
        scope = ("Home + shared copies" if selected else "All Homes") if en else (
            "所选 Home 及共享副本" if selected else "全部 Home"
        )
        if tree:
            one = self.query_one("#library-this-tree", Checkbox).value
            if one:
                scope = "Selected tree" if en else "仅所选主会话树"
            else:
                scope += " · All trees" if en else " · 全部主会话树"
        elif op == "delete":
            scope = "Selection" if en else "按选择删除"
        desc = _operation_desc(op, self._lang)
        hint = self.query_one("#library-action-hint", Static)
        hint.set_class(op in _SAFE_OPERATIONS, "hint-safe")
        hint.set_class(op in _DANGER_OPERATIONS, "hint-danger")
        hint.tooltip = f"{scope}\n{desc}"
        if tight:
            hint.update(f"{scope} · {desc}" if op == "delete" else scope)
        else:
            hint.update(f"{scope}\n{desc}")

    @on(Input.Changed, "#library-workspace")
    @on(Select.Changed, "#library-home")
    def filters(self) -> None:
        if not self._filter_refresh_pending:
            self._filter_refresh_pending = self.call_later(self._refresh_filters)

    def _refresh_filters(self) -> bool:
        self._filter_refresh_pending = False
        if self._library is None or self._drawn_filters == self._filter_scope():
            return False
        self._draw()
        return True

    @on(Select.Changed, "#library-category")
    def category_changed(self) -> None:
        selector = self.query_one("#library-category", Select)
        selector.tooltip = category_hint(selector.value, self._lang)
        self._cancel_auto_preview()
        self._preview_seq += 1
        self._draw()
        if hasattr(self.app, "_update_shortcut_footer"):
            self.app._update_shortcut_footer()

    @on(Input.Submitted, "#library-workspace")
    def search_submitted(self) -> None:
        self.query_one(DataTable).focus()

    @on(DataTable.RowHighlighted, "#library-table")
    def highlighted(self, event: DataTable.RowHighlighted) -> None:
        key = event.row_key.value
        if key in self._visible:
            item = self._visible[key]
            self._current = item
            if self._is_wide():
                if self._details_match(item):
                    return
                if self._in_flight and self._in_flight[:2] == (item.key, self._lang):
                    return
                self._schedule_auto_preview(item)

    @on(DataTable.RowSelected, "#library-table")
    def detail_selected(self, event: DataTable.RowSelected) -> None:
        item = self._visible.get(event.row_key.value)
        if item:
            self._open_detail(item)

    def _open_detail(
        self,
        item: Entry,
        *,
        seq: int | None = None,
        focus_inspector: bool | None = None,
    ) -> None:
        self._cancel_auto_preview()
        if seq is None:
            self._preview_seq += 1
            seq = self._preview_seq
        if focus_inspector is None:
            focus_inspector = not self._is_wide()
        self._in_flight = (item.key, self._lang, seq)
        home = self._selected_home() or item.home
        self._fetch_detail(item, home, self._lang, seq, focus_inspector)

    @work(thread=True, exclusive=True, group="library-detail")
    def _fetch_detail(
        self,
        item: Entry,
        home: Path,
        lang: str,
        seq: int,
        focus_inspector: bool,
    ) -> None:
        try:
            data = library_data.detail(item, home, lang=lang)
        except Exception as exc:
            self.app.call_from_thread(self._detail_failed, seq, str(exc) or type(exc).__name__)
            return
        self.app.call_from_thread(self._apply_detail, item, data, lang, seq, focus_inspector)

    def _detail_failed(self, seq: int, message: str) -> None:
        if self._in_flight and self._in_flight[2] == seq:
            self._in_flight = None
        if seq == self._preview_seq:
            self._status(message, error=True)

    def _format_detail(self, summary: str, suggestion: str) -> Text:
        colors = self._table_colors()
        lines = summary.splitlines()
        out = Text()
        in_anomalies = False
        for idx, line in enumerate(lines):
            if idx > 0:
                out.append("\n")
            if idx == 0:
                out.append(line, style="bold")
            elif idx == 1:
                out.append(line, style=colors["muted"])
                in_anomalies = True
            elif in_anomalies:
                if line == "":
                    in_anomalies = False
                else:
                    severe = (
                        "不同物理正文" in line
                        or "distinct physical rollout" in line
                        or "正文缺失" in line
                        or "Rollout body missing" in line
                    )
                    tone = colors["error"] if severe else colors["warning"]
                    out.append(line, style=f"bold {tone}")
            else:
                out.append(line)
        if suggestion:
            if lines:
                out.append("\n")
            out.append(suggestion, style=f"bold {colors['info']}")
        return out

    def _render_detail_body(self) -> None:
        if not self.is_mounted or not self._detail_summary:
            return
        self.query_one("#library-detail", Static).update(
            self._format_detail(self._detail_summary, self._detail_suggestion)
        )

    def _apply_detail(
        self,
        item: Entry,
        data: tuple[str, str, str],
        lang: str,
        seq: int,
        focus_inspector: bool,
    ) -> None:
        if self._in_flight and self._in_flight[2] == seq:
            self._in_flight = None
        if (
            not self.is_mounted
            or seq != self._preview_seq
            or self._current != item
            or item.key not in self._visible
        ):
            return
        summary, healthy, resume = data
        self._details = item
        self._details_lang = lang
        self._command, suggestion = resume.split("\n", 1)
        self._detail_summary = summary
        self._detail_suggestion = suggestion
        self._render_detail_body()
        health = self.query_one("#library-health", Static)
        health.update(Text(healthy))
        health.display = False
        self._update_health_toggle_label()
        self.query_one("#library-health-toggle", Button).disabled = not healthy
        resume_node = self.query_one("#library-resume", Static)
        resume_node.update(Text(self._command))
        resume_node.display = bool(self._command)
        self.query_one("#library-copy-id", Button).disabled = False
        self.query_one("#library-copy-resume", Button).disabled = item.path is None or not self._command
        area = self.query_one("#library-area")
        if focus_inspector:
            area.add_class("show-details")
            if self.display:
                self.query_one("#library-copy-id", Button).focus()
        elif self._is_wide():
            area.remove_class("show-details")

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

    def _delete(self, selected: Path | None) -> None:
        entries = [self._visible[key] for key in self._visible if key in self._checked]
        if not entries and self._current:
            entries = [self._current]
        if not entries or self._library is None:
            self._status(
                "Select sessions to preview deletion." if self._lang == "en" else "请选择要预览删除的会话。"
            )
            return
        steps_by_home: dict[Path, dict] = {}
        confirmations = []
        subagents = self.query_one("#library-subagents", Checkbox).value
        for entry in entries:
            home = selected or entry.home
            row = entry.copies.get(home)
            if row is None:
                msg = (
                    f"{entry.thread} lacks an index in {home}. Preview Align session indexes on F4."
                    if self._lang == "en"
                    else f"{entry.thread} 缺索引。到 F4 选 {home.name} → 补齐会话索引 → 预览单项。"
                )
                self._status(msg)
                return
            step = steps_by_home.setdefault(
                home,
                {"op": "delete", "home": str(home), "targets": [], "subagents": subagents},
            )
            step["targets"].append(entry.thread)
            if row.category == "main":
                step["allow_main"] = True
            if row.category == "main" or row.thread_source == "user":
                confirmations.append(_unique_prefix(entry, self._library.entries, home))
        present_plans(
            self,
            list(steps_by_home.values()),
            self._status,
            phrase=" ".join(dict.fromkeys(confirmations)),
            refreshed=self._load,
        )

    def _preview_empty(self) -> None:
        if self._refresh_filters():
            return
        entries = [
            item
            for key, item in self._visible.items()
            if item.empty and (not self._checked or key in self._checked)
        ]
        if not entries:
            self._status(
                "No empty sessions in current filter." if self._lang == "en" else "当前筛选范围内没有空会话。"
            )
            return
        selected = self._selected_home()
        if any(e.conflict or not e.record or (selected and selected not in e.copies) for e in entries):
            self._status(
                "Check the Home and preview Align session indexes on F4. Resolve file conflicts first."
                if self._lang == "en"
                else "缺索引请到 F4 预览「补齐会话索引」。正文冲突请先核对各 Home 文件。"
            )
            return
        step = {
            "op": "prune-empty",
            "home": str(selected) if selected else None,
            "targets": [entry.thread for entry in entries],
        }
        present_plans(self, [step], self._status, refreshed=self._load)

    def _selected_tree(self, selected: Path | None) -> tuple[Path, str] | None:
        entry = self._current
        if not self._library or not entry or entry.key not in self._visible or entry.conflict:
            return None
        home = selected or entry.home
        row = entry.copies.get(home)
        if not row:
            return None
        if row.category == "main":
            return home, row.id
        root_id = row.root_main_id
        for root in self._library.entries:
            if root.thread == root_id and not root.conflict:
                root_row = root.copies.get(home)
                if root_row and root_row.category == "main":
                    return home, root_row.id
        return None

    def _preview(self) -> None:
        if self._refresh_filters():
            return
        if self.has_class("empty-only"):
            self._preview_empty()
            return
        operation = self.query_one("#library-action", Select).value
        selected = self._selected_home()
        if operation == "delete":
            self._delete(selected)
            return
        step = {"op": operation, "home": str(selected) if selected else None}
        if operation in {"repair-spawn-index", "prune-subagents"}:
            if self.query_one("#library-this-tree", Checkbox).value:
                tree = self._selected_tree(selected)
                if not tree:
                    self._status(
                        "Select Main Threads and a root. For missing indexes, preview Align session indexes on F4."
                        if self._lang == "en"
                        else "请先切换到「主会话（含子代理）」并定位主会话；缺索引请到 F4 补齐。"
                    )
                    return
                home, thread = tree
                step.update(home=str(home), thread=thread)
            else:
                step["all"] = True
        present_plans(self, [step], self._status, refreshed=self._load)

    @on(Button.Pressed)
    def choose(self, event: Button.Pressed) -> None:
        name = event.button.id
        actions = {
            "library-refresh": self._load,
            "library-return": self.action_show_library,
            "library-select-all": self.action_select_all_matching,
            "library-select-none": self.action_clear_selection,
            "library-expand-toggle": self.action_toggle_all_branches,
            "library-options-btn": self.action_toggle_options,
            "library-preview": self._preview,
            "empty-preview": self._preview_empty,
            "library-copy-id": self.action_copy_id,
            "library-copy-resume": self.action_copy_resume,
        }
        if name in actions:
            actions[name]()
        if name == "library-health-toggle":
            health = self.query_one("#library-health", Static)
            health.display = not health.display
            self._update_health_toggle_label()
            if health.display:
                self.call_after_refresh(health.scroll_visible, animate=False)
