"""F2 quota and managed Home page for the complete CodexDeck installation."""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path
from time import monotonic
from typing import Any

from codexdeck.presentation.tui.theme import state_colors
from codexdeck.utils import operator_text, redact_sensitive
from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.widgets import Button, DataTable, Static

from codex_auto import cli, quota
from codex_auto.constants import AUTO_DIR, config_directory
from codex_auto.home_archive import archive_path
from codex_auto.home_wake import wake_skip_reason
from codex_auto.homes import DEFAULT_HOME, home_path
from codex_auto.rotation import RotationState

from .groups import (
    GroupChoice,
    GroupConflict,
    GroupEdit,
    GroupEditor,
    GroupNameChange,
    GroupPicker,
    apply_group,
    apply_group_name_change,
    choose_group,
    describe_group,
    group_choice,
)
from .homes import (
    CreatedHome,
    CreateHomeDialog,
    DefaultConflict,
    DefaultPlan,
    DeletePlan,
    clear_marker,
    create_managed_home,
    describe_deletion,
    edit_settings,
    home_ref,
    remove_managed_home,
    set_default,
    verify_home,
)
from .page_help import show_quota_help
from .panel_common import CSS_PATH, Choice, ChoiceDialog
from .panel_data import (
    SWITCH,
    PanelConfig,
    norm_lang,
    percent,
    query_stopped,
    quota_style,
    quota_summary,
    recent_rotation_events,
    status_style,
    subcell_bar,
    timestamp_label,
    translate_blocker,
    translate_status,
)
from .panel_data import compact_summary as compact_summary
from .panel_layout import compose_workspace
from .panel_membership import change_membership, update_memberships
from .panel_rows import QuotaRows
from .panel_single import copy_path, extra_detail, wake_one
from .panel_tabs import GroupTab, browse_menu, config_line, load_views, update_tabs
from .tasks import Task, busy, current, notify_busy, submit

WAKE_CONFIRMATION_SECONDS = 120


@dataclass
class RowProgress:
    label: str
    reason: str = ""
    changed: str = ""
    expires_at: float | None = None


@dataclass(frozen=True)
class BatchResult:
    confirmed: frozenset[str]
    total: int
    stopped: bool
    wake_error: str | None = None
    version: tuple[int, int] | None = None


def _view_scope(view: quota.QuotaView) -> tuple[str | None, frozenset[str]]:
    return view.group, frozenset(row.name for row in view.rows if row.in_scope)


class QuotaPage(Vertical):
    CSS_PATH = CSS_PATH
    BINDINGS = [
        Binding("j", "cursor_down", "下一行", show=False),
        Binding("k", "cursor_up", "上一行", show=False),
        Binding("comma", "cycle_group(-1)", "上一组", show=False),
        Binding("full_stop", "cycle_group(1)", "下一组", show=False),
        Binding("o", "toggle_outsiders", "其他 Home", show=False),
        Binding("R", "refresh_one", "查此 Home", show=False),
        Binding("w", "wake_one", "唤醒此 Home", show=False),
        Binding("r", "refresh_quota", "查当前页额度", show=False),
        Binding("W", "wake_quota", "唤醒 5h 窗口", show=False),
        Binding("d", "set_default", "设为默认", show=False),
        Binding("c", "clear_marker", "解除限额标记", show=False),
        Binding("n", "create_home", "新建 Home", show=False),
        Binding("x", "delete_home", "删除 Home", show=False),
        Binding("t", "toggle_rotation", "自动轮换", show=False),
        Binding("g", "pick_group", "组管理", show=False),
        Binding("h", "show_history", "轮换记录", show=False),
        Binding("i", "show_settings", "环境与对齐", show=False),
    ]

    def __init__(self, directory: Path | None = None) -> None:
        super().__init__(id="deck-quota")
        self.directory = directory if directory is not None else AUTO_DIR
        self._config: PanelConfig | None = None
        self._view: quota.QuotaView | None = None
        self._rows: dict[str, quota.QuotaRow] = {}
        self._progress: dict[str, RowProgress] = {}
        self._running_names: set[str] = set()
        self._query_running = False
        self._batch_version: tuple[int, int] | None = None
        self._batch_confirmed: frozenset[str] | None = None
        self._batch_scope: tuple[str | None, frozenset[str]] | None = None
        self._quota_rows = QuotaRows(self)
        self._groups = {}
        self._active_group = None
        self._group_views = {}
        self._following = True
        self._browsing = None
        self._query_target = ""
        self._displayed_text: dict[str, str] = {}
        self._lang_override: str | None = None
        self._track_width = 6
        self._show_bars = True
        self._receipt_state: tuple[str, str] = ("", "")
        self._blocked_names: frozenset[str] = frozenset()
        self._last_footer_running = False

    def _lang(self) -> str:
        if self._lang_override is not None:
            return self._lang_override
        return norm_lang(getattr(self.app, "language", "zh"))

    def _en(self) -> bool:
        return self._lang() == "en"

    def _width(self) -> int:
        if self.size.width > 0:
            return self.size.width + 2
        try:
            if self.app.size.width > 0:
                return self.app.size.width
        except Exception:
            pass
        return 80

    def compose(self) -> ComposeResult:
        yield from compose_workspace()

    @property
    def _table(self) -> DataTable:
        return self.query_one("#quota-table", DataTable)

    def _layout_metrics(self, width: int) -> tuple[int, int, bool]:
        if width < 60:
            return max(30, width - 5), 0, False
        if width < 80:
            return max(40, width - 5), 0, False
        if width < 100:
            return max(58, width - 5), 8, True
        # Wide >= 100: left panel is 5fr, right panel is 3fr (min-width 34, max-width 48).
        inner = max(96, width - 2)
        usable = inner - 1
        right_w = min(48, max(34, (usable * 3) // 8))
        left_w = max(50, usable - right_w)
        table_avail = max(40, left_w - 4 - 1)
        track = 6 if table_avail < 58 else 7 if table_avail < 68 else 8
        return table_avail, track, True

    def _sync_layout(self) -> None:
        if not self.is_mounted:
            return
        width = self._width()
        wide = width >= 100
        mini = width < 60
        compact_bar = width < 76
        short_h = 0 < self.size.height <= 18
        tight_h = 0 < self.size.height < 18
        self.set_class(wide, "quota-wide")
        self.set_class(not wide, "quota-narrow")
        self.set_class(mini, "quota-mini")
        self.set_class(compact_bar, "quota-compact-bar")
        self.set_class(short_h, "quota-short-h")
        self.set_class(tight_h, "quota-tight-h")
        self._sync_columns(width)
        self._sync_chrome_labels()

    def _sync_columns(self, width: int) -> None:
        self._quota_rows.sync_columns(width)

    def browse_group(self, name: str | None) -> None:
        if name is not None and name not in self._groups:
            return
        self._following = False
        self._browsing = name
        self.refresh_page()
        self._table.focus()

    def action_cycle_group(self, step: int) -> None:
        names = (None, *sorted(self._groups))
        current_group = self._view.group if self._view else None
        index = names.index(current_group) if current_group in names else 0
        self.browse_group(names[(index + step) % len(names)])

    def action_toggle_outsiders(self) -> None:
        self._quota_rows.toggle_outsiders()

    def on_data_table_row_label_selected(self, event: DataTable.RowLabelSelected) -> None:
        self._table.move_cursor(row=event.row_index)

    def _rotation_toggle_label(self, *, en: bool, mini: bool) -> str:
        switch_on = self._config.switch_enabled if self._config else False
        prefix = "Auto" if en else ("轮换" if mini else "自动轮换")
        if not switch_on:
            state = "Off" if en else "关"
            return f"{prefix}: {state} t"
        blocker = self._config.blocker if self._config else None
        issue = self._group_views[self._active_group].issue if self._group_views else None
        has_group = bool(self._active_group)
        if not has_group or blocker == "未选择轮换组" or (issue and issue.startswith("轮换组不存在：")):
            state = ("No grp" if mini else "No group") if en else "待选组"
        elif blocker in {"当前 Home 不在轮换组", "默认或环境 Home 目录无效"}:
            state = ("Out" if mini else "Out of group") if en else "未入组"
        elif blocker == "显式指定 Home":
            state = "Paused" if en else "暂停"
        elif blocker:
            state = ("Inact" if mini else "Inactive") if en else "未生效"
        else:
            state = "On" if en else "开"
        return f"{prefix}: {state} t"

    def _sync_chrome_labels(self) -> None:
        if not self.is_mounted:
            return
        en = self._en()
        mini = self._width() < 90
        is_group = bool(self._view and self._view.group in self._groups)
        narrow_running = self._width() < 60 and self._query_running
        if en:
            labels = {
                "#quota-create-group": "+ Group",
                "#quota-groups": "Groups g",
                "#quota-create": "New Home n",
                "#quota-history": "History h",
                "#quota-settings": "Auto Info i",
                "#quota-refresh": "Check r" if narrow_running else ("Check Group r" if is_group else "Check All r"),
                "#quota-wake": "Wake W" if narrow_running else "Wake 5h W",
                "#quota-stop": "Stop ^K",
                "#quota-activate": "Activate",
                "#quota-edit": "Edit" if narrow_running else "Edit Group",
                "#quota-refresh-one": "Check Home R",
                "#quota-wake-one": "Wake Home w",
                "#quota-default": "Set Default d",
                "#quota-clear": "Clear Limit c",
                "#quota-copy": "Copy Path",
                "#quota-delete": "Remove Home x",
            }
        else:
            labels = {
                "#quota-create-group": "+ 建组",
                "#quota-groups": "组管理 g",
                "#quota-create": "新建 Home n",
                "#quota-history": "轮换记录 h",
                "#quota-settings": "环境与对齐 i",
                "#quota-refresh": "查额度 r" if narrow_running else ("查本组额度 r" if is_group else "查全部额度 r"),
                "#quota-wake": "唤醒 W" if narrow_running else ("唤醒本组5h W" if is_group else "唤醒全部5h W"),
                "#quota-stop": "停止 ^K",
                "#quota-activate": "启用" if narrow_running else "启用本组",
                "#quota-edit": "编辑" if narrow_running else "编辑本组",
                "#quota-refresh-one": "查此 Home R",
                "#quota-wake-one": "唤醒此 Home w",
                "#quota-default": "设为默认 d",
                "#quota-clear": "解除限额标记 c",
                "#quota-copy": "复制路径",
                "#quota-delete": "删除 Home x",
            }

        for selector, text in labels.items():
            btn = self.query_one(selector, Button)
            if str(btn.label) != text:
                btn.label = text
        self.query_one("#quota-more-tabs", Button).tooltip = "Browse groups" if en else "浏览全部轮换组"
        self.query_one("#quota-create-group", Button).tooltip = "New rotation group" if en else "新建轮换组"

        toggle_text = self._rotation_toggle_label(en=en, mini=mini)
        toggle_btn = self.query_one("#quota-toggle", Button)
        if str(toggle_btn.label) != toggle_text:
            toggle_btn.label = toggle_text

    def on_mount(self) -> None:
        self._sync_layout()
        self.query_one("#quota-stop", Button).display = False
        self._table.focus()
        self.call_after_refresh(self.refresh_page)
        self.set_interval(2, self._poll_local)

    def on_resize(self, event: events.Resize) -> None:
        self._sync_layout()
        self._show_detail()
        if self._view:
            update_tabs(self)

    def apply_language(self, lang: str) -> None:
        self._lang_override = norm_lang(lang)
        self._sync_layout()
        self.refresh_page()
        if self._receipt_state[0]:
            self._notice(self._receipt_state[0], severity=self._receipt_state[1])

    def footer_hints(self, lang: str = "zh") -> tuple[tuple[str, str, str], ...]:
        en = norm_lang(lang) == "en"
        hints: list[tuple[str, str, str]] = []
        if self._query_running:
            hints.append(("Ctrl+K", "Stop" if en else "停止", "ctrl+k"))
        if en:
            hints.extend((
                ("r", "Refresh", "r"),
                ("W", "Wake", "W"),
                ("d", "Default", "d"),
                ("g", "Groups", "g"),
                ("t", "Rotate", "t"),
                ("n", "New", "n"),
                ("?", "Help", "question_mark"),
            ))
        else:
            hints.extend((
                ("r", "查额度", "r"),
                ("W", "唤醒", "W"),
                ("d", "默认", "d"),
                ("g", "轮换组", "g"),
                ("t", "轮换", "t"),
                ("n", "新建", "n"),
                ("?", "帮助", "question_mark"),
            ))
        return tuple(hints)

    def palette_commands(self, lang: str = "zh") -> list[tuple[str, str, Callable[[], None]]]:
        en = norm_lang(lang) == "en"
        if en:
            return [
                ("Home: Check Home (R)", "Probe quota for the selected Home only", self.action_refresh_one),
                ("Home: Wake Home (w)", "Check one Home and confirm before sending hi", self.action_wake_one),
                ("Home: Copy Path", "Copy the selected Home path", lambda: copy_path(self)),
                ("Home: Membership", "Join or leave the displayed group", lambda: change_membership(self)),
                ("Quota: Other Homes (o)", "Toggle Homes outside the current group", self.action_toggle_outsiders),
                ("Quota: Check Scope Quota (r)", "Probe remaining 5h & week quota across displayed Homes", self.action_refresh_quota),
                ("Quota: Wake 5h Window (W)", "Probe quota and wake eligible Homes", self.action_wake_quota),
                ("Quota: Stop running query", "Cancel active quota probe while keeping confirmed results", self._stop_query),
                ("Quota: Set Default Home (d)", "Set highlighted Home as next default launch Home", self.action_set_default),
                ("Quota: Clear Limit (c)", "Clear limit/cooldown marker on highlighted Home", self.action_clear_marker),
                ("Quota: New Home (n)", "Create a new isolated Home under ~/.multicodex", self.action_create_home),
                ("Quota: Remove Home (x)", "Choose archive or permanent removal", self.action_delete_home),
                ("Quota: Rotation Groups (g)", "Select, create, reorder, or delete rotation groups", self.action_pick_group),
                ("Quota: Toggle Auto-Rotation (t)", "Enable or disable automatic Home rotation", self.action_toggle_rotation),
                ("Quota: Rotation History (h)", "View recent rotation events for highlighted Home", self.action_show_history),
                ("Quota: Auto Info (i)", "View Auto configuration, env overrides, and new-Home alignment", self.action_show_settings),
                ("Quota: Home Details (Enter)", "Open detailed view for highlighted Home", self._show_detail_dialog),
                ("Quota: Usage guide", "View 3-step onboarding and 5h wake guide", lambda: show_quota_help(self)),
            ]
        return [
            ("Home: 查此 Home (R)", "仅查询选中 Home", self.action_refresh_one),
            ("Home: 唤醒此 Home (w)", "确认后尝试唤醒选中 Home", self.action_wake_one),
            ("Home: 复制路径", "复制选中的 Home 路径", lambda: copy_path(self)),
            ("Home: 加入或移出本组", "加入或移出当前查看的组", lambda: change_membership(self)),
            ("额度: 其他 Home (o)", "展开或收起不在当前组内的 Home", self.action_toggle_outsiders),
            ("额度: 查当前页额度 (r)", "并发探测当前标签下各 Home 的 5h 与周剩余额度", self.action_refresh_quota),
            ("额度: 唤醒 5h 窗口 (W)", "探测额度并确认后唤醒符合条件的 Home", self.action_wake_quota),
            ("额度: 停止正在进行的查询", "中断当前额度探测并保留已确认结果", self._stop_query),
            ("额度: 设为默认 (d)", "将当前选中 Home 设为下次默认启动目录", self.action_set_default),
            ("额度: 解除限额标记 (c)", "清除当前选中 Home 的限额冷却标记", self.action_clear_marker),
            ("额度: 新建 Home (n)", "在 ~/.multicodex 下新建独立管理 Home", self.action_create_home),
            ("额度: 删除 Home (x)", "选择归档或彻底删除子 Home（需输入名称确认）", self.action_delete_home),
            ("额度: 组管理 (g)", "切换、创建、排序或删除轮换组", self.action_pick_group),
            ("额度: 开关自动轮换 (t)", "切换 Auto 自动轮换开关", self.action_toggle_rotation),
            ("额度: 轮换记录 (h)", "查看当前选中 Home 的近期轮换事件", self.action_show_history),
            ("额度: 环境与对齐 (i)", "查看 Auto 配置、环境变量覆盖与新建对齐开关", self.action_show_settings),
            ("额度: 查看当前 Home 详情 (Enter)", "弹窗展示当前选中 Home 的完整信息", self._show_detail_dialog),
            ("额度: 用法说明", "查看三步上手流程与 5h 窗口唤醒说明", lambda: show_quota_help(self)),
        ]

    def _running_homes(self) -> set[str]:
        active = getattr(self.app, "deck_active_homes", ())
        running = set()
        if active:
            for name, row in self._rows.items():
                try:
                    if row.exists and home_path(name) in active:
                        running.add(name)
                except (OSError, ValueError):
                    continue
        return running

    def _poll_local(self) -> None:
        if self.screen is self.app.screen and self.display and self.is_on_screen:
            self.refresh_page()

    def _update_text(self, key: str, text: str | Text) -> None:
        if isinstance(text, Text):
            signature = f"rich:{text.plain}:{text.spans}"
            if self._displayed_text.get(key) != signature:
                self._displayed_text[key] = signature
                self.query_one(f"#{key}", Static).update(text)
            return
        if self._displayed_text.get(key) != text:
            self._displayed_text[key] = text
            safe = "\n".join(
                operator_text(redact_sensitive(line), max_cells=240) for line in text.split("\n")
            )
            self.query_one(f"#{key}", Static).update(safe)

    def _batch_file_version(self) -> tuple[int, int] | None:
        try:
            stat = (self.directory / "quota-query.json").stat()
            return stat.st_ino, stat.st_mtime_ns
        except FileNotFoundError:
            return None

    def refresh_page(self) -> None:
        if not self.is_mounted:
            return
        self._sync_layout()
        lang = self._lang()
        en = lang == "en"
        try:
            version = self._batch_file_version()
            if not self._query_running and version != self._batch_version:
                self._batch_confirmed = None
                self._progress.clear()
                self._batch_version = version
            state = RotationState(self.directory)
            self._blocked_names = frozenset(state.blocked)
            view = load_views(self, state)
            previous = self._view
            if (
                self._query_running and previous is not None
                and _view_scope(view) == _view_scope(previous)
            ):
                view = replace(
                    view, short=previous.short, week=previous.week, checked_at=previous.checked_at,
                    batch_scope=previous.batch_scope, batch_confirmed=previous.batch_confirmed,
                    batch_total=previous.batch_total, batch_interrupted=previous.batch_interrupted,
                )
        except (OSError, ValueError, RuntimeError) as error:
            self._view = None
            self._config = None
            self._groups = {}
            self._group_views = {}
            self._blocked_names = frozenset()
            update_tabs(self)
            prefix = "Failed to read local quota state" if en else "本地额度状态读取失败"
            self._update_text("quota-summary", f"{prefix} · {error}")
            self._update_text("quota-config", "")
            self._show_rows(())
            self._sync_chrome_labels()
            self._update_controls()
            return

        self._view = view
        update_tabs(self)
        prefix = ("Viewing " if en else "查看组 ") if view.group else ""
        text = prefix + quota_summary(view, lang=lang, counts=self._width() >= 80)
        if view.issue:
            text += f" · {translate_blocker(view.issue, lang)}"
        self._update_text("quota-summary", text)
        self._update_text("quota-config", config_line(self))
        self._show_rows(view.rows)
        self._sync_chrome_labels()
        self._update_controls()

    def _selected_name(self) -> str | None:
        return self._quota_rows.selected_name()

    def _invalidate_progress(self, row: quota.QuotaRow) -> bool:
        previous = self._rows.get(row.name)
        progress = self._progress.get(row.name)
        expired = progress is not None and progress.expires_at is not None and monotonic() >= progress.expires_at
        if expired or previous is None or previous.status != row.status or previous.available != row.available:
            self._progress.pop(row.name, None)
            return True
        return False

    def _show_rows(self, rows: tuple[quota.QuotaRow, ...]) -> None:
        for row in rows:
            self._invalidate_progress(row)
        self._rows = {row.name: row for row in rows}
        self._running_names = self._running_homes()
        self._quota_rows.render()
        self._show_detail()

    def _semantic_style(self, token: str) -> str:
        if not token or token == "dim":
            return token
        try:
            if self.screen.has_class("monochrome"):
                return token
            theme = self.app.current_theme
            if theme.ansi:
                return token
            colors = state_colors(theme.dark, theme.name)
            return {
                "cyan": colors["info"],
                "green": colors["success"],
                "yellow": colors["warning"],
                "red": colors["error"],
            }.get(token, token)
        except Exception:
            return token

    def _track_style(self) -> str:
        try:
            if self.screen.has_class("monochrome"):
                return "dim"
            theme = self.app.current_theme
            if theme.ansi:
                return "dim"
            muted = state_colors(theme.dark, theme.name).get("muted", "#64748b")
            return f"dim {muted}"
        except Exception:
            return "dim"

    def _outside_group(self, row: quota.QuotaRow) -> bool:
        view = self._view
        return bool(view and view.group and not view.issue and not row.in_scope)

    def _cells(self, row: quota.QuotaRow) -> tuple[Text, ...]:
        lang = self._lang()
        result = self._progress.get(row.name)
        raw_status = result.label if result and row.available else row.status
        short, week = row.short, row.week
        failed = bool(result and result.label == "查询失败")
        stale = row.stale or failed
        if stale:
            short = row.previous_short if short is None else short
            week = row.previous_week if week is None else week
        name = row.name
        outside = self._outside_group(row)
        running = name in self._running_names
        is_default = bool(self._config and row.name == self._config.default)
        base_style = "dim" if outside else ""
        if running:
            name = "● " + name
            base_style = "bold " + (base_style or self._semantic_style("cyan"))
        name_cell = Text(name, style=base_style, overflow="ellipsis", no_wrap=True)
        if running and outside:
            name_cell.stylize(self._semantic_style("cyan"), 0, 1)
        if is_default:
            name_cell.append(" [default]" if lang == "en" else " [默认]", style="dim")
        s_style = self._semantic_style(status_style(raw_status, in_scope=not outside))
        short_stale = failed or row.short is None
        week_stale = failed or row.week is None
        short_style = self._semantic_style(quota_style(
            short, stale=short_stale, in_scope=not outside,
        ))
        week_style = self._semantic_style(quota_style(
            week, stale=week_stale, in_scope=not outside,
        ))
        track_style = self._track_style()
        short_cell = (
            subcell_bar(
                short, track_width=self._track_width, style=short_style,
                track_style=track_style, stale=short_stale,
            )
            if self._show_bars
            else Text(percent(short, stale=short_stale), style=short_style, justify="right")
        )
        week_cell = (
            subcell_bar(
                week, track_width=self._track_width, style=week_style,
                track_style=track_style, stale=week_stale,
            )
            if self._show_bars
            else Text(percent(week, stale=week_stale), style=week_style, justify="right")
        )
        return (
            name_cell,
            Text(translate_status(raw_status, lang), style=s_style, overflow="ellipsis", no_wrap=True),
            short_cell,
            week_cell,
        )

    def _update_row_cells(self, row: quota.QuotaRow) -> None:
        self._quota_rows.update(row)

    def _detail_renderable(self, row: quota.QuotaRow, *, full: bool) -> Text:
        lang = self._lang()
        en = lang == "en"
        progress = self._progress.get(row.name)
        raw_status = row.status
        outside = self._outside_group(row)
        failed = progress is not None and progress.label == "查询失败"
        stale = row.stale or failed
        s_style = self._semantic_style(status_style(raw_status, in_scope=not outside))
        flags: list[str] = []
        if config := self._config:
            if row.name == config.default:
                flags.append("Next default" if en else "下次默认")
            if row.name == config.launch_home and "CODEX_HOME" in config.overrides:
                flags.append("Env CODEX_HOME" if en else "环境指定")
        if row.name in self._running_names:
            flags.append("Running" if en else "运行中")
        if row.duplicate_account:
            flags.append("Duplicate account?" if en else "疑似重复账号")
        if row.blocked_until is not None:
            prefix = "Recover" if en else "恢复"
            flags.append(f"{prefix} {timestamp_label(row.blocked_until, lang)}")

        short = row.previous_short if stale and row.short is None else row.short
        week = row.previous_week if stale and row.week is None else row.week
        short_stale = failed or row.short is None
        week_stale = failed or row.week is None
        short_style = self._semantic_style(quota_style(
            short, stale=short_stale, in_scope=not outside,
        ))
        week_style = self._semantic_style(quota_style(
            week, stale=week_stale, in_scope=not outside,
        ))
        short_reset = timestamp_label(row.short_reset, lang)
        week_reset = timestamp_label(row.week_reset, lang)

        def safe(value: str) -> str:
            return operator_text(redact_sensitive(value), max_cells=240)

        out = Text()
        out.append(safe(row.name) + " ", style="bold")
        out.append("· ", style="dim")
        out.append(safe(translate_status(row.status, lang)), style=s_style)
        if outside:
            label = "Outside current rotation group" if en else "未加入当前轮换组"
            out.append(" · ", style="dim")
            out.append(label, style=self._semantic_style("yellow"))
        if flags:
            out.append(" ")
            out.append("· ", style="dim")
            out.append(safe(" · ".join(flags)), style="dim")

        if full:
            track_style = self._track_style()
            out.append("\n")
            out.append("5h    " if en else "5h  ", style="dim")
            out.append_text(subcell_bar(
                short, track_width=8, style=short_style, track_style=track_style, stale=short_stale,
            ))
            out.append(safe(f"  ·  reset {short_reset}" if en else f"  ·  5h 重置 {short_reset}"), style="dim")
            out.append("\n")
            out.append("Week  " if en else "周  ", style="dim")
            out.append_text(subcell_bar(
                week, track_width=8, style=week_style, track_style=track_style, stale=week_stale,
            ))
            out.append(safe(f"  ·  reset {week_reset}" if en else f"  ·  周 重置 {week_reset}"), style="dim")
            meta: list[str] = []
            if row.checked_at is not None:
                lbl = ("Stale" if stale else "Checked") if en else ("旧值" if stale else "读取")
                meta.append(f"{lbl} {timestamp_label(row.checked_at, lang)}")
            if progress:
                meta.append(translate_status(progress.label, lang))
                if progress.changed:
                    meta.append(progress.changed)
                if progress.reason:
                    meta.append(translate_status(progress.reason, lang))
            if meta:
                out.append("\n" + safe(" · ".join(meta)), style="dim")
            if extra := extra_detail(self, row):
                out.append("\n" + safe(extra))
            return out

        windows = (
            f"5h reset {short_reset} · Week reset {week_reset}"
            if en
            else f"5h 重置 {short_reset} · 周 重置 {week_reset}"
        )
        if row.checked_at is not None:
            lbl = ("Stale" if stale else "Checked") if en else ("旧值" if stale else "读取")
            windows += f" · {lbl} {timestamp_label(row.checked_at, lang)}"
        if progress:
            windows += f" · {translate_status(progress.label, lang)}"
            if progress.changed:
                windows += f" · {progress.changed}"
            if progress.reason:
                windows += f" · {translate_status(progress.reason, lang)}"
        out.append("\n" + safe(windows))
        if extra := extra_detail(self, row):
            out.append("\n" + safe(extra), style="dim")
        return out

    def _show_detail(self) -> None:
        row = self._rows.get(self._selected_name() or "")
        update_memberships(self, row)
        en = self._en()
        if row is None:
            self._update_text("quota-detail-title", "── Current Home ──" if en else "── 当前 Home ──")
            self._update_text("quota-detail", "No Homes found" if en else "暂无 Home")
            return
        title = f"── Current Home: {row.name} ──" if en else f"── 当前 Home: {row.name} ──"
        self._update_text("quota-detail-title", title)
        wide = self._width() >= 100
        if getattr(self, "_detail_name", None) != row.name:
            self._detail_name = row.name
            self.query_one("#quota-detail-scroll").scroll_home(animate=False)
        self._update_text("quota-detail", self._detail_renderable(row, full=wide))

    def _update_controls(self) -> None:
        running = self._query_running
        selected = self._rows.get(self._selected_name() or "")
        has_home = bool(selected and selected.exists)
        loaded = self._config is not None
        group = self._view.group if self._view else None
        valid = group in self._groups
        batch_blocked = not loaded or running or bool(self._view.issue)
        stopper = self.query_one("#quota-stop", Button)
        stopper.display = running
        stopper.disabled = not running
        activate_btn = self.query_one("#quota-activate", Button)
        activate_btn.display = valid and group != self._active_group
        edit_btn = self.query_one("#quota-edit", Button)
        edit_btn.display = valid
        has_marker = bool(selected and selected.name in self._blocked_names)
        clear_btn = self.query_one("#quota-clear", Button)
        clear_btn.display = has_marker
        for key, disabled in (
            ("refresh", batch_blocked),
            ("wake-one", running or not loaded or not has_home),
            ("copy", not has_home),
            ("create-group", not loaded),
            ("more-tabs", not loaded),
            ("activate", not valid or group == self._active_group or "CODEX_AUTO_HOME_GROUP" in os.environ),
            ("edit", not valid),
            ("refresh-one", running or not loaded or not has_home),
            ("wake", batch_blocked),
            ("default", not loaded or not has_home),
            ("groups", not loaded),
            ("create", running or not loaded),
            ("delete", running or not has_home or selected.name == DEFAULT_HOME),
            ("toggle", not loaded),
            ("clear", running or not has_home or not has_marker),
            ("history", not has_home),
            ("settings", not loaded),
        ):
            self.query_one(f"#quota-{key}", Button).disabled = disabled
        if running != self._last_footer_running:
            self._last_footer_running = running
            updater = getattr(self.app, "_update_shortcut_footer", None)
            if callable(updater):
                updater()

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        self._show_detail()
        self._update_controls()

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        self._show_detail_dialog()

    def _show_detail_dialog(self) -> None:
        row = self._rows.get(self._selected_name() or "")
        if row is None:
            return
        title = f"Home Details · {row.name}" if self._en() else f"Home 详情 · {row.name}"
        body = self._detail_renderable(row, full=True).plain
        if row.exists:
            try:
                body += f"\n{home_path(row.name)}"
            except (OSError, ValueError):
                pass
        self.app.push_screen(ChoiceDialog(title, body))

    def _notice(self, message: str, *, severity: str = "") -> None:
        self._receipt_state = (message, severity)
        self._update_text("quota-receipt", message)
        receipt = self.query_one("#quota-receipt", Static)
        receipt.set_class(severity == "error", "receipt-error")
        receipt.set_class(severity == "warn", "receipt-warn")
        receipt.set_class(severity == "ok", "receipt-ok")

    def _run(
        self, title: str, work: Callable[[Task], object],
        done: Callable[[Any], None] | None = None, *, lane: str = "exclusive",
    ) -> None:
        def applied(result: object) -> None:
            self.refresh_page()
            if done:
                done(result)
            else:
                self._notice(str(result), severity="ok")

        def failed(message: str) -> None:
            self.refresh_page()
            prefix = "Operation failed" if self._en() else "操作未完成"
            self._notice(f"{prefix} · {translate_status(message, self._lang())}", severity="error")

        if submit(self, title, work, applied, failed=failed, lane=lane):
            self._notice(title + "…")

    def _display_progress(
        self, name: str, result: RowProgress,
        row: quota.QuotaRow | None = None,
        receipt: str = "",
    ) -> None:
        if result.label == "唤醒确认":
            result = replace(result, expires_at=monotonic() + WAKE_CONFIRMATION_SECONDS)
        self._progress[name] = result
        if current_row := self._rows.get(name):
            if row is not None:
                self._rows[name] = replace(
                    row, in_scope=current_row.in_scope, duplicate_account=current_row.duplicate_account,
                )
            self._update_row_cells(self._rows[name])
        if receipt:
            self._notice(receipt)
        self._show_detail()

    def _refresh_one(self) -> None:
        name = self._selected_name()
        if not name or busy(self, lane="quota") or not self._rows[name].exists:
            return
        target = home_ref(name)

        def query(task: Task) -> None:
            config, _, _ = cli.parse_wrapper_args([], directory=self.directory)
            binary = cli.resolve_real_codex(config["codex_bin"])
            # Pin the selected directory through the read and cache commit.
            with quota.quota_probe_lock(self.directory, stop=task.stop, wait=False) as acquired:
                task.checkpoint()
                if not acquired:
                    raise quota.ProbeError("已有额度查询或 Home 操作正在进行，请稍后重试")
                verify_home(target)
                result = quota._refresh_home(
                    binary, self.directory, name, stop=task.stop, verify_target=lambda: verify_home(target),
                )
                if result.reason:
                    raise quota.ProbeError(result.reason)
                # Single-Home probes never dispatch a wake or publish a batch receipt.

        def finish(error: str = "") -> None:
            self._query_running = False
            if query_stopped(error):
                self.refresh_page()
                self._display_progress(name, RowProgress("查询已停止"))
                self._notice(f"{name} · {translate_status('查询已停止', self._lang())}")
                return
            if not error:
                self._progress.pop(name, None)
                if self._batch_confirmed is not None:
                    self._batch_confirmed = self._batch_confirmed.union({name})
            self.refresh_page()
            if error:
                self._notice(f"{name} · {translate_status(error, self._lang())}", severity="warn")
            else:
                label = "Quota refreshed" if self._en() else "额度已刷新"
                self._notice(f"{name} · {label}", severity="ok")

        if submit(
            self, "Check Home quota" if self._en() else "单个 Home 额度查询", query, lambda _: finish(),
            cancellable=True, failed=finish, lane="quota",
        ):
            self._query_running = True
            label = "Checking quota" if self._en() else "正在查询额度"
            self._notice(f"{name} · {label}")
            self._update_controls()

    def _confirm_wake(self) -> None:
        en = self._en()
        if busy(self, lane="quota"):
            notify_busy(self)
            return
        if self._view is None:
            self._notice("Loading Homes" if en else "正在加载 Home", severity="warn")
            return
        if en:
            title = "Confirm query and wake"
            detail = (
                'Waking sends a "hi" message to eligible Homes to start a new 5h quota window '
                "and may consume a small amount of quota.\n\n"
                "Use Refresh (r) to check quota without sending messages."
            )
            label = "Confirm wake"
        else:
            title = "确认查询并唤醒"
            detail = (
                "唤醒会向符合条件的 Home 发送一条 hi 消息，以提前开启新的 5h 额度窗口，"
                "这可能会消耗少量额度。\n\n"
                "若只需查看剩余额度，请使用「只查额度」(r)。"
            )
            label = "确认唤醒"
        expected = _view_scope(self._view)
        target = self._view.group or ("All Homes" if en else "全部 Home")
        count = sum(r.exists and r.in_scope for r in self._view.rows)
        detail = f"{target} · {count} Home\n{detail}"

        def confirm(choice):
            if choice != "quota-confirm-wake":
                return
            self.refresh_page()
            if not self._view or _view_scope(self._view) != expected:
                self._notice("Scope changed. Retry." if en else "查询范围已变化，请重新确认", severity="warn")
                return
            self._start_query(True)

        self.app.push_screen(
            ChoiceDialog(
                title,
                detail,
                (Choice("quota-confirm-wake", label, "warning"),),
                tone="warning",
            ),
            confirm,
        )

    def _start_query(self, wake: bool) -> None:
        en = self._en()
        if busy(self, lane="quota"):
            notify_busy(self)
            return
        if self._view is None:
            self._notice("Loading Homes" if en else "正在加载 Home", severity="warn")
            return
        scope = _view_scope(self._view)
        group = self._view.group
        targets = tuple(row.name for row in self._view.rows if row.exists and row.in_scope)
        if self._view.issue or not targets:
            self._notice("No targets" if en else "无可查询目标，请选择有效的组或全部 Home", severity="warn")
            return
        self._query_target = f"{group or ('All' if en else '全部')} ({len(targets)})"
        update_tabs(self)
        self._query_running = True
        self._progress.clear()
        for row in self._rows.values():
            self._update_row_cells(row)

        def finished(result: BatchResult) -> None:
            self._query_running = False
            self._query_target = ""
            current_version = self._batch_file_version()
            is_current = result.version is not None and result.version == current_version
            if is_current:
                self._batch_version = result.version
                self._batch_confirmed = result.confirmed
                self._batch_scope = scope
            for progress in self._progress.values():
                progress.changed = ""
            self.refresh_page()
            en_now = self._en()
            if result.stopped:
                label = translate_status("查询已停止", self._lang())
                sev = ""
            elif len(result.confirmed) != result.total:
                label = "Partial query complete" if en_now else "部分查询完成"
                sev = "warn"
            elif result.total:
                label = "Query complete" if en_now else "查询完成"
                sev = "ok"
            else:
                label = "No Homes to probe" if en_now else "没有可查询的 Home"
                sev = "warn"
            label += " · " + (group or ("All" if en_now else "全部"))
            if en_now:
                err = translate_status(result.wake_error, "en") if result.wake_error else ""
                suffix = f" · wake incomplete · {err}" if err else ""
                self._notice(f"{label} · confirmed {len(result.confirmed)}/{result.total}{suffix}", severity=sev)
            else:
                suffix = f" · 唤醒未完成 · {result.wake_error}" if result.wake_error else ""
                self._notice(f"{label} · 已确认 {len(result.confirmed)}/{result.total}{suffix}", severity=sev)

        def failed(message: str) -> None:
            self._query_running = False
            self._query_target = ""
            self.refresh_page()
            if query_stopped(message):
                self._notice(translate_status("查询已停止", self._lang()))
                return
            prefix = "Query failed" if self._en() else "查询未完成"
            self._notice(f"{prefix} · {translate_status(message, self._lang())}", severity="error")

        task_title = (
            ("Quota query & wake" if wake else "Quota query")
            if en
            else ("额度查询并唤醒" if wake else "额度查询")
        )
        started = submit(
            self, task_title,
            lambda task: self._query(task, wake, group, targets, en=en),
            finished, cancellable=True, failed=failed, lane="quota",
        )
        self._query_running = started
        if not started:
            self._query_target = ""
            update_tabs(self)
        if started:
            self._notice(
                "Querying · preserving previous totals" if en else "正在查询 · 保留上次合计",
            )
        self._update_controls()

    def _query(
        self, task: Task, wake: bool, group: str | None, targets: tuple[str, ...], *, en: bool = False,
    ) -> BatchResult:
        if not targets:
            return BatchResult(frozenset(), 0, False)
        state = RotationState(self.directory)
        config, _, _ = cli.parse_wrapper_args([], directory=self.directory)
        binary = cli.resolve_real_codex(config["codex_bin"])
        confirmed: set[str] = set()
        candidates = set()
        skipped = {}
        complete = 0
        final_version = None
        receipts: dict[str, quota.QuotaReceipt] = {}

        def record_batch() -> None:
            nonlocal final_version
            quota.persist_quota_batch(
                self.directory, f"group:{group}" if group is not None else "all",
                len(confirmed), len(targets), interrupted=task.stop.is_set(),
            )
            final_version = self._batch_file_version()

        try:
            with closing(quota.refresh_quota(
                binary, self.directory, list(targets), stop=task.stop, receipts=receipts,
            )) as queried:
                for name, result in queried:
                    complete += 1
                    if result.reason is None:
                        confirmed.add(name)
                    if result.wake:
                        candidates.add(name)
                    fresh = None
                    committed = receipts.pop(name, None)
                    if result.reason is None and committed is not None:
                        fresh = committed.row
                        if wake and not result.wake:
                            skipped[name] = committed.wake_skip
                    elif result.reason is None:
                        state.load()
                        entry = quota.load_snapshots(self.directory).get(name)
                        if wake and not result.wake:
                            skipped[name] = wake_skip_reason(entry)
                        fresh = quota.quota_row(
                            state, name, time.time(), entry,
                            exists=True, in_scope=False,
                        )
                    if query_stopped(result.reason):
                        progress = RowProgress("查询已停止")
                    elif result.reason is not None:
                        progress = RowProgress("查询失败", result.reason)
                    else:
                        progress = RowProgress(result.after)
                    change = (
                        f"{result.before} → {result.after}" if result.before != result.after else ""
                    )
                    receipt = (
                        f"Quota check {complete}/{len(targets)} · confirmed {len(confirmed)}"
                        if en
                        else f"额度查询 {complete}/{len(targets)} · 已确认 {len(confirmed)}"
                    )
                    task.progress(receipt)
                    task.post(
                        self._display_progress, name,
                        replace(progress, changed=change), fresh, receipt,
                    )
                    if complete == len(targets):
                        record_batch()
        except quota.ProbeError:
            if not task.stop.is_set():
                raise
        finally:
            stopped = task.stop.is_set()
            if 0 < complete < len(targets):
                record_batch()
        wake_error = None
        if wake and not stopped:
            for name in targets:
                if name in candidates:
                    task.post(self._display_progress, name, RowProgress("唤醒候选"))
                elif name in confirmed:
                    task.post(
                        self._display_progress, name, RowProgress("跳过唤醒", skipped[name]),
                    )

            def report(name: str, status: str, reason: str | None) -> None:
                if query_stopped(reason):
                    task.post(self._display_progress, name, RowProgress("查询已停止"))
                    return
                labels = {
                    "pending": "待发送", "sent": "已发待核", "confirmed": "唤醒确认",
                    "skipped": "跳过唤醒", "failed": "唤醒失败",
                }
                label = labels.get(status, status)
                task.progress(f"{name} · {translate_status(label, 'en' if en else 'zh')}")
                task.post(self._display_progress, name, RowProgress(label, reason or ""))

            ordered = [name for name in targets if name in candidates]
            if ordered:
                try:
                    scope_options = {} if group is None else {"group": group}
                    quota.wake_quota(
                        binary, self.directory, ordered, stop=task.stop, on_progress=report,
                        **scope_options,
                    )
                except (OSError, ValueError, RuntimeError) as error:
                    wake_error = str(error)
        return BatchResult(
            frozenset(confirmed), len(targets), stopped or task.stop.is_set(),
            wake_error, final_version,
        )

    def _set_default(self) -> None:
        if self._config is None or not (name := self._selected_name()):
            return
        state = RotationState(self.directory)
        target = home_ref(name)
        plan = DefaultPlan(target, self._config.default)
        group = self._active_group if self._active_group in self._groups else None
        members = tuple(state.groups.get(group, ()))
        if group and name not in members:
            en = self._en()
            self.app.push_screen(
                ChoiceDialog(
                    f"Set default · {name}" if en else f"设为默认 · {name}",
                    f"This Home is outside group {group}." if en else f"此 Home 位于 {group} 组外。",
                    (
                        Choice("quota-only-default", "Default only" if en else "仅设为默认"),
                        Choice(
                            "quota-join-default",
                            "Join & set default" if en else "加组并设为默认",
                            "primary",
                        ),
                    ),
                ),
                lambda choice: self._apply_default(
                    replace(plan, group=group, members=members)
                    if choice == "quota-join-default" else plan,
                ) if choice else None,
            )
        else:
            self._apply_default(plan)

    def _apply_default(self, plan: DefaultPlan) -> None:
        def done(result: str | DefaultConflict) -> None:
            if isinstance(result, DefaultConflict):
                self._confirm_default(
                    result.name, plan.home.name,
                    lambda: self._apply_default(replace(plan, expected=result.name)),
                )
            else:
                self._notice(result, severity="ok")

        en = self._en()
        self._run(
            "Set default Home" if en else "设置默认 Home",
            lambda _: set_default(self.directory, plan, en=en),
            done,
            lane="config",
        )

    def _confirm_default(self, current_name: str, target: str, retry: Callable[[], None]) -> None:
        en = self._en()
        self.app.push_screen(
            ChoiceDialog(
                "Default Home changed" if en else "默认 Home 已变更",
                (
                    f"Current default is now {current_name}. Set to {target}?"
                    if en
                    else f"当前默认已变为 {current_name}。设为 {target}？"
                ),
                (Choice("quota-confirm-default", "Confirm" if en else "确认", "primary"),),
            ),
            lambda choice: retry() if choice else None,
        )

    def _create_home(self) -> None:
        if self._config is None:
            return
        state = RotationState(self.directory)
        default = self._config.default
        automatic = tuple(sorted(state.auto_join))
        self.app.push_screen(
            CreateHomeDialog(automatic),
            lambda result: self._apply_create(result[0], default if result[1] else None, automatic)
            if result else None,
        )

    def _apply_create(self, name: str, expected: str | None, automatic: tuple[str, ...]) -> None:
        def done(result: CreatedHome | DefaultConflict) -> None:
            if isinstance(result, DefaultConflict):
                self._confirm_default(
                    result.name, name, lambda: self._apply_create(name, result.name, automatic),
                )
                return
            en = self._en()
            if en:
                parts = [f"Created {result.name}"]
                if result.made_default:
                    parts.append("set as default")
                if result.joined:
                    parts.append("auto-joined " + ", ".join(result.joined))
                receipt = " · ".join(parts)
                detail = f"Log in from another terminal\n{result.login_command}"
            else:
                parts = [f"已创建 {result.name}"]
                if result.made_default:
                    parts.append("已设为默认")
                if result.joined:
                    parts.append("已自动加入 " + "、".join(result.joined))
                receipt = " · ".join(parts)
                detail = f"在其他终端登录\n{result.login_command}"
            if result.aligned:
                parts.append("indexes aligned" if en else "会话索引已对齐")
                receipt = " · ".join(parts)
            self._notice(receipt, severity="ok")
            self.app.push_screen(ChoiceDialog(receipt, detail, copy_text=result.login_command))

        self._run(
            "Create Home" if self._en() else "创建 Home",
            lambda _: create_managed_home(self.directory, name, expected, expected_groups=automatic),
            done,
        )

    def _delete_home(self) -> None:
        if not (name := self._selected_name()):
            return
        home = home_ref(name)
        self._run(
            "Inspect Home" if self._en() else "检查 Home 内容",
            lambda _: describe_deletion(self.directory, home),
            self._confirm_deletion,
        )

    def _confirm_deletion(self, plan: DeletePlan) -> None:
        en = self._en()
        name = plan.home.name
        self.app.push_screen(
            ChoiceDialog(
                f"Remove Home · {name}" if en else f"移除 Home · {name}",
                "Keep a private archive or permanently delete local files. Shared sessions stay."
                if en else "归档保留整个目录（不释放空间），或彻底删除本地数据。共享会话正文保留。",
                (
                    Choice("quota-archive", "Archive" if en else "归档保留", "warning"),
                    Choice("quota-purge", "Delete" if en else "彻底删除", "error"),
                ),
            ),
            lambda choice: self._confirm_method(plan, retire=choice == "quota-archive")
            if choice in {"quota-purge", "quota-archive"} else None,
        )

    def _confirm_method(self, plan: DeletePlan, *, retire: bool) -> None:
        en = self._en()
        name = plan.home.name
        if en:
            groups = ", ".join(plan.groups) or "None"
            empty = f"\nGroups to remove · {', '.join(plan.empty_groups)}" if plan.empty_groups else ""
            relationships = ", ".join(plan.shared) or "No matching shared links"
            reset = f"\nDefault Home will reset to {DEFAULT_HOME}." if plan.default else ""
            detail = (
                f"Private archive · {archive_path(plan.home.path)}\n"
                "Login files stay in the private archive. Verify references to the original path."
                if retire else "Permanently deletes local files including login, images, skills, caches and indexes. "
                "Checks active usage and protects shared history & Goals before deletion."
            )
            explanation = f"{detail}\nShared session dirs · {relationships}\nAffected groups · {groups}{empty}{reset}"
            title = f"{'Archive' if retire else 'Delete'} Home · {name}"
            btn_label = "Archive" if retire else "Delete"
        else:
            groups = "、".join(plan.groups) or "无"
            empty = f"\n删除空组 · {'、'.join(plan.empty_groups)}" if plan.empty_groups else ""
            relationships = "、".join(plan.shared) or "无符合规则的共享链接"
            reset = f"\n默认 Home 将恢复为 {DEFAULT_HOME}。" if plan.default else ""
            detail = (
                f"私有归档 · {archive_path(plan.home.path)}\n"
                "登录文件保存在私有归档中。依赖原路径的引用需要复核。"
                if retire else "将彻底删除本地配置、登录态、图片、技能、缓存和独立索引。删除前检查使用状态并保护历史与 Goal。"
            )
            explanation = f"{detail}\n共享会话目录 · {relationships}\n受影响的轮换组 · {groups}{empty}{reset}"
            title = f"{'归档' if retire else '删除'} Home · {name}"
            btn_label = "归档" if retire else "删除"
        self.app.push_screen(
            ChoiceDialog(
                title,
                explanation + "\n" + plan.inventory.describe(english=en, retire=retire, purge=not retire),
                (Choice("quota-confirm-delete", btn_label, "warning" if retire else "error"),),
                confirm_name=name,
                tone="warning" if retire else "error",
            ),
            lambda choice: self._run(
                title, lambda _: remove_managed_home(self.directory, plan, retire=retire, en=en),
            ) if choice else None,
        )

    def _activate(self) -> None:
        if self._view and self._view.group in self._groups:
            state = RotationState(self.directory)
            choice = group_choice(state, self._view.group)
            if state.selected != self._config.selected or choice.group.members != self._groups[self._view.group]:
                raise ValueError(
                    "Group members changed. Refresh and try again."
                    if self._en() else "组成员已变更，请刷新后重试"
                )
            self._handle_group(choice)

    def _editor(self, name: str | None) -> None:
        self.app.push_screen(GroupEditor(name, RotationState(self.directory)), self._prepare_group)

    def _pick_group(self) -> None:
        state = RotationState(self.directory)
        self.app.push_screen(
            GroupPicker(state, os.environ.get("CODEX_AUTO_HOME_GROUP"),
                        summaries={name or "": data for name, data in self._group_views.items()}),
            self._handle_group,
        )

    def _handle_group(self, result: GroupChoice | GroupEdit | GroupNameChange | tuple | None) -> None:
        en = self._en()
        if isinstance(result, GroupChoice):
            def selected(message):
                self._following = True
                self.refresh_page()
                self._notice(message, severity="ok")
            self._run(
                "Select rotation group" if en else "选择轮换组",
                lambda _: choose_group(self.directory, result, en=en),
                selected,
                lane="config",
            )
        elif isinstance(result, GroupEdit):
            self._prepare_group(result)
        elif isinstance(result, GroupNameChange):
            def renamed(message):
                self.browse_group(result.name)
                self._notice(message, severity="ok")
            self._run(
                "Save rotation group" if en else "保存轮换组",
                lambda _: apply_group_name_change(self.directory, result, en=en),
                renamed,
                lane="config",
            )
        elif result is not None:
            self.app.push_screen(GroupEditor(*result), self._prepare_group)

    def _prepare_group(self, edit: GroupEdit | None) -> None:
        if edit is None:
            return
        if edit.value is not None:
            self._apply_group(edit)
            return
        lang = self._lang()
        en = lang == "en"
        self.app.push_screen(
            ChoiceDialog(
                f"Delete Group · {edit.name}" if en else f"删除轮换组 · {edit.name}",
                describe_group(edit.expected, lang=lang),
                (Choice("quota-delete-group", "Delete group" if en else "删除组", "error"),),
                confirm_name=edit.name,
                tone="error",
            ),
            lambda choice: self._apply_group(edit) if choice else None,
        )

    def _apply_group(self, edit: GroupEdit) -> None:
        def done(result: str | GroupConflict) -> None:
            if isinstance(result, GroupConflict):
                lang = self._lang()
                en = lang == "en"
                cur_label = "Current" if en else "当前"
                sub_label = "Submitted" if en else "此次提交"
                self.app.push_screen(
                    ChoiceDialog(
                        f"Group changed · {edit.name}" if en else f"轮换组已变更 · {edit.name}",
                        f"{cur_label} · {describe_group(result.current, lang=lang)}\n"
                        f"{sub_label} · {describe_group(edit.value, lang=lang)}",
                        (Choice("quota-group-overwrite", "Overwrite" if en else "确认覆盖", "warning"),),
                        tone="warning",
                    ),
                    lambda choice: self._apply_group(replace(edit, expected=result.current))
                    if choice else None,
                )
            else:
                if edit.value and not edit.expected:
                    self.browse_group(edit.name)
                self._notice(result, severity="ok")

        en = self._en()
        self._run(
            "Save rotation group" if en else "保存轮换组",
            lambda _: apply_group(self.directory, edit, en=en),
            done,
            lane="config",
        )

    def _toggle_rotation(self) -> None:
        def toggle(_: Task) -> str:
            with edit_settings(self.directory) as values:
                enabled = values.get(SWITCH, "1").strip().lower() in {"0", "false", "no", "off"}
                values[SWITCH] = "1" if enabled else "0"
            if self._en():
                result = "Auto-rotate enabled" if enabled else "Auto-rotate disabled"
                if SWITCH in os.environ or os.environ.get("CODEX_NO_AUTO_SWITCH") == "1":
                    result += " · env override active"
            else:
                result = "已开启自动轮换" if enabled else "已关闭自动轮换"
                if SWITCH in os.environ or os.environ.get("CODEX_NO_AUTO_SWITCH") == "1":
                    result += " · 环境覆盖仍生效"
            return result

        self._run("Toggle auto-rotation" if self._en() else "设置自动轮换", toggle, lane="config")

    def _clear_marker(self) -> None:
        if not (name := self._selected_name()):
            return
        target = home_ref(name)
        expected = RotationState(self.directory).quota_version(name)
        en = self._en()
        if not expected[1]:
            self._notice(f"{name} has no quota marker" if en else f"{name} 没有额度标记")
            return
        self.app.push_screen(
            ChoiceDialog(
                f"Clear quota marker · {name}" if en else f"清除额度标记 · {name}",
                (
                    "Auto-rotation will re-evaluate this Home after clearing."
                    if en
                    else "清除后自动轮换会重新评估此 Home。"
                ),
                (Choice("quota-confirm-clear", "Clear" if en else "清除", "warning"),),
                tone="warning",
            ),
            lambda choice: self._run(
                "Clear quota marker" if en else "清除额度标记",
                lambda _: clear_marker(self.directory, target, expected, en=en),
            ) if choice else None,
        )

    def _history(self) -> None:
        lang = self._lang()
        title = "Rotation History" if lang == "en" else "轮换记录"
        self.app.push_screen(ChoiceDialog(
            title, recent_rotation_events(self.directory, self._selected_name(), lang=lang),
        ))

    def _settings(self) -> None:
        if not self._config:
            return
        config = self._config
        view = self._view
        state = RotationState(self.directory)
        lang = self._lang()
        en = lang == "en"
        batch = "No probe yet" if en else "暂无记录"
        view = self._group_views.get(self._active_group)
        if view is not None and view.checked_at is not None:
            batch = timestamp_label(view.checked_at, lang)
            if view.batch_confirmed is not None and view.batch_total is not None:
                lbl = "confirmed" if en else "已确认"
                batch += f" · {lbl} {view.batch_confirmed}/{view.batch_total}"
            if view.batch_interrupted:
                batch += " · interrupted" if en else " · 已中断"
        group = view.group if view else None
        order = " → ".join(state.groups.get(group, ())) or ("Not set" if en else "未设置")
        options, _, _ = cli.parse_wrapper_args([], directory=self.directory)
        try:
            binary = cli.resolve_real_codex(options["codex_bin"])
        except (OSError, ValueError):
            binary = "Executable not found" if en else "未找到可执行程序"
        if en:
            body = (
                f"Default Home · {config.default}\n"
                f"Env launch Home · {config.launch_home or 'unmanaged'}\n"
                f"Saved group · {config.selected or 'None'}\n"
                f"Effective group · {group or 'None'}\n"
                f"Rotation order · {order}\n"
                f"Saved auto-rotate · {'On' if config.saved_switch else 'Off'}\n"
                f"Effective auto-rotate · {'On' if config.switch_enabled else 'Off'}\n"
                f"Status · {translate_blocker(config.blocker, lang) if config.blocker else 'Ready (local interactive session)'}\n"
                f"Env overrides · {', '.join(config.overrides) or 'None'}\n"
                f"Last probe · {batch}\n"
                f"Config dir · {config_directory(self.directory)}\n"
                f"State dir · {self.directory}\n"
                f"Native Codex · {binary}"
            )
            title = "Auto Info"
        else:
            body = (
                f"默认 Home · {config.default}\n环境启动 Home · {config.launch_home or '未管理'}\n"
                f"保存选组 · {config.selected or '未选择'}\n"
                f"有效轮换组 · {group or '未选择'}\n轮换顺序 · {order}\n"
                f"保存自动轮换 · {'开' if config.saved_switch else '关'}\n"
                f"有效自动轮换 · {'开' if config.switch_enabled else '关'}\n"
                f"运行条件 · {config.blocker or '就绪（本地交互会话）'}\n"
                f"环境覆盖 · {'、'.join(config.overrides) or '无'}\n"
                f"最近查询 · {batch}\n配置目录 · {config_directory(self.directory)}\n"
                f"状态目录 · {self.directory}\n原生 Codex · {binary}"
            )
            title = "环境与对齐"
        enabled = cli.align_new_home(self.directory)
        if en:
            label = "Auto-align new Homes: On" if enabled else "Auto-align new Homes: Off"
            explanation = "Automatically copies main Home session indexes when creating a new Home (if off, align later in F4)."
            line = f"Auto-align new Homes · {'On' if enabled else 'Off (manual)'}\n{explanation}"
        else:
            label = "新建 Home 自动补索引：开" if enabled else "新建 Home 自动补索引：关"
            explanation = "新建 Home 时自动从主 Home 复制历史会话索引（关闭时仅新建空目录，可在 F4 补齐）。"
            line = f"新建 Home 自动补索引 · {'开' if enabled else '关（手动）'}\n{explanation}"

        def toggle(choice: str | None) -> None:
            if choice != "quota-toggle-align":
                return

            def save(_: Task) -> str:
                cli.set_new_home_alignment(self.directory, not enabled)
                if en:
                    return "Auto-align new Homes disabled" if enabled else "Auto-align new Homes enabled"
                return "已关闭新建 Home 自动补索引" if enabled else "已开启新建 Home 自动补索引"

            self._run("Auto-align new Homes" if en else "新建 Home 自动补索引", save, lane="config")

        self.app.push_screen(ChoiceDialog(
            title, f"{line}\n{body}", (Choice("quota-toggle-align", label, "primary"),),
        ), toggle)

    def _stop_query(self) -> None:
        if self._query_running and (task := current(self)) is not None:
            task.stop.set()
            msg = "Stopping · keeping confirmed results" if self._en() else "正在停止 · 已提交的结果会保留"
            self._notice(msg, severity="warn")

    def action_cursor_down(self) -> None:
        if self._table.row_count > 0:
            self._table.action_cursor_down()

    def action_cursor_up(self) -> None:
        if self._table.row_count > 0:
            self._table.action_cursor_up()

    def action_refresh_quota(self) -> None:
        if not self.query_one("#quota-refresh", Button).disabled:
            self._start_query(False)

    def action_wake_quota(self) -> None:
        if not self.query_one("#quota-wake", Button).disabled:
            self._confirm_wake()

    def action_refresh_one(self) -> None:
        if not self.query_one("#quota-refresh-one", Button).disabled:
            self._safe_invoke(self._refresh_one)

    def action_wake_one(self) -> None:
        if not self.query_one("#quota-wake-one", Button).disabled:
            self._safe_invoke(lambda: wake_one(self))

    def action_set_default(self) -> None:
        if not self.query_one("#quota-default", Button).disabled:
            self._safe_invoke(self._set_default)

    def action_clear_marker(self) -> None:
        if not self.query_one("#quota-clear", Button).disabled:
            self._safe_invoke(self._clear_marker)

    def action_create_home(self) -> None:
        if not self.query_one("#quota-create", Button).disabled:
            self._safe_invoke(self._create_home)

    def action_delete_home(self) -> None:
        if not self.query_one("#quota-delete", Button).disabled:
            self._safe_invoke(self._delete_home)

    def action_toggle_rotation(self) -> None:
        if not self.query_one("#quota-toggle", Button).disabled:
            self._safe_invoke(self._toggle_rotation)

    def action_pick_group(self) -> None:
        if not self.query_one("#quota-groups", Button).disabled:
            self._safe_invoke(self._pick_group)

    def action_show_history(self) -> None:
        if not self.query_one("#quota-history", Button).disabled:
            self._safe_invoke(self._history)

    def action_show_settings(self) -> None:
        if not self.query_one("#quota-settings", Button).disabled:
            self._safe_invoke(self._settings)

    def _safe_invoke(self, action: Callable[[], None]) -> None:
        try:
            action()
        except (OSError, ValueError, RuntimeError) as error:
            self._notice(str(error), severity="error")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.disabled:
            return
        button = event.button.id
        if isinstance(event.button, GroupTab):
            self.browse_group(event.button.group)
        elif button == "quota-refresh":
            self._start_query(False)
        elif button == "quota-wake":
            self._confirm_wake()
        elif button == "quota-stop":
            self._stop_query()
        else:
            action = {
                "quota-refresh-one": self._refresh_one,
                "quota-wake-one": self.action_wake_one,
                "quota-more-tabs": lambda: browse_menu(self),
                "quota-outsiders": self.action_toggle_outsiders,
                "quota-membership": lambda: change_membership(self),
                "quota-copy": lambda: copy_path(self),
                "quota-activate": self._activate,
                "quota-create-group": lambda: self._editor(None),
                "quota-edit": lambda: self._editor(self._view.group),
                "quota-default": self._set_default,
                "quota-groups": self._pick_group,
                "quota-create": self._create_home,
                "quota-delete": self._delete_home,
                "quota-toggle": self._toggle_rotation,
                "quota-clear": self._clear_marker,
                "quota-history": self._history,
                "quota-settings": self._settings,
            }.get(button)
            if action:
                self._safe_invoke(action)
