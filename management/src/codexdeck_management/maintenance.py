"""F4 maintenance page and structured review screens for library operations."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from uuid import UUID

from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.widgets import Button, Checkbox, Input, Select, Static

from . import maintenance_backend as backend
from .config_panel import ConfigPanel
from .i18n import (
    MAINT,
    OP_LABELS,
    normalize_lang,
    op_description,
    op_label,
    prune_hint,
)
from .page_help import GuideDialog
from .panel_common import MarkedCheckbox
from .storage_panel import StoragePanel
from .tasks import busy, submit
from .views.maintenance_confirm import PlanScreen as PlanScreen
from .views.maintenance_guidance import next_steps, result_heading
from .views.maintenance_summary import _app_lang as _app_lang
from .views.maintenance_summary import _collect_protected as _collect_protected
from .views.maintenance_summary import _format_plan_cli as _format_plan_cli
from .views.maintenance_summary import _format_step_detail as _format_step_detail
from .views.maintenance_summary import _info_only_plan as _info_only_plan
from .views.maintenance_summary import _is_monochrome as _is_monochrome
from .views.maintenance_summary import _plan_metrics as _plan_metrics
from .views.maintenance_summary import _readonly_plan as _readonly_plan
from .views.maintenance_summary import _result_homes as _result_homes
from .views.maintenance_summary import _theme_colors as _theme_colors
from .views.maintenance_summary import _zero_target_plan as _zero_target_plan
from .views.maintenance_summary import describe as describe
from .views.maintenance_summary import status_renderable as status_renderable
from .views.maintenance_summary import status_text as status_text

_COMPACT_SCOPE_HINT = {
    "zh": "r 重扫 · o 预览当前 · p 预览勾选",
    "en": "r Rescan · o Focused · p Selected",
}
_COMPACT_COMBO_HINT = {
    "zh": "Tab 切换 · 空格勾选 · 圆点项仅单步",
    "en": "Tab move · Space check · Dot = single only",
}


def _single_task_label(op: str, lang: str) -> Text:
    label = Text()
    label.append("·   ", style="dim")
    label.append(op_label(op, lang))
    return label

LABELS = OP_LABELS["zh"]
PRUNE_TOOLS = ("prune", "prune-reviews", "prune-sidechats", "prune-archived", "prune-ghosts")
SINGLE_TOOLS = (
    "clean",
    "prune",
    "vacuum",
    "dedup-installs",
    "history-stats",
    "prune-history",
    "sync",
    "align",
    "recover",
    "restore-history",
    "prune-reviews",
    "prune-sidechats",
    "prune-archived",
    "prune-ghosts",
)
_HISTORY_CACHE_TOOLS = frozenset({"history-stats", "prune-history", "restore-history"})


def _refresh_select_options(selector: Select, options: list[tuple[str, str]], target: str) -> None:
    with selector.prevent(Select.Changed):
        selector.set_options(options)
        selector.value = target
        label = next((prompt for prompt, value in options if value == target), "")
        try:
            selector.query_one("SelectCurrent").update(label)
        except NoMatches:
            pass


def present_plans(
    widget,
    steps: list[dict],
    status: Callable[[str], None],
    *,
    phrase: str = "",
    refreshed: Callable[[], None] | None = None,
    on_rows: Callable[[list[dict]], None] | None = None,
    combo: bool = False,
) -> None:
    lang = _app_lang(widget)
    strings = MAINT[lang]
    allow_quota = not combo and backend.quota_safe_preview(steps)

    def can_show_dialog() -> bool:
        return widget.is_mounted and widget.display and widget.screen is widget.app.screen

    def previewed(plans: list[dict]) -> None:
        if not plans:
            status(strings["preview_cancelled"])
            return
        if busy(widget) and not all(_readonly_plan(plan) for plan in plans):
            # Annotate only the displayed preview. Re-preview obtains a fresh
            # token after the other tasks finish, without changing the plan.
            note = ("Preview only while other tasks run. Click Re-preview when they finish."
                    if lang == "en" else "其他任务运行中，当前仅可查看。结束后点「重新预览」再执行。")
            plans = [{**plan, "issues": [*plan["issues"], note]} for plan in plans]
        if any(plan["issues"] for plan in plans):
            status(strings["preview_blocked"])
        elif all(_info_only_plan(plan) for plan in plans):
            status(strings["preview_readonly"])
        elif all(_zero_target_plan(plan) for plan in plans):
            status(strings["preview_noop"])
        else:
            status(strings["preview_ready"])
        if can_show_dialog():
            widget.app.push_screen(PlanScreen(plans, phrase, lang=lang), chosen)
        else:
            status(strings["preview_return"])

    def chosen(answer: str | None) -> None:
        if answer == "retry":
            present_plans(
                widget,
                steps,
                status,
                phrase=phrase,
                refreshed=refreshed,
                on_rows=on_rows,
                combo=combo,
            )
        if answer != "apply":
            return

        def finished(rows: list[dict]) -> None:
            language = _app_lang(widget)
            report = status_text(rows, lang=language)
            if on_rows is not None:
                on_rows(rows)
            else:
                status(report)
            title, tone = result_heading(rows, plans_holder, language)
            if can_show_dialog():
                widget.app.push_screen(GuideDialog(title, report, tone=tone))
            if refreshed is not None:
                refreshed()

        if not submit(
            widget,
            strings["task_execute"],
            lambda task: backend.request("execute", plans_holder, progress=task.progress),
            finished,
            failed=failed,
        ):
            status(strings["task_busy"])

    # The preview result survives only for this dialog callback.
    plans_holder: list[dict] = []

    def show(plans: list[dict]) -> None:
        plans_holder.extend(plans)
        previewed(plans)

    def failed(message):
        status(message)
        if not can_show_dialog() or "已取消" in message or "已中断" in message:
            return
        title = "Action failed" if lang == "en" else "操作未完成"
        advice = ("Check the scope and preview again." if lang == "en"
                  else "核对目标范围和错误原因，返回后重新预览。")
        hints = next_steps([{"step": step, "issues": [message]} for step in steps], lang)
        detail = "\n".join([message, *(hints or [advice])])
        widget.app.push_screen(GuideDialog(title, detail, tone="error"))

    if submit(
        widget,
        strings["task_preview"],
        lambda task: backend.request("preview", steps, stop=task.stop, allow_quota=allow_quota),
        show,
        failed=failed,
        cancellable=True,
        lane="read" if allow_quota else "exclusive",
    ):
        status(strings["previewing"])
    else:
        status(strings["task_busy"])


_STATUS_KEYS = (
    "select_step",
    "sync_main",
    "history_restore_scope",
    "task_busy",
    "previewing",
    "preview_cancelled",
    "preview_blocked",
    "preview_ready",
    "preview_readonly",
    "preview_noop",
    "preview_return",
)
_WARN_STATUS_KEYS = frozenset({
    "select_step",
    "sync_main",
    "history_restore_scope",
    "task_busy",
    "preview_blocked",
    "preview_cancelled",
    "preview_return",
})


class MaintenancePage(Vertical):
    CSS_PATH = "maintenance.tcss"
    BINDINGS = [
        Binding("r", "rescan", "Rescan", show=False),
        Binding("p", "preview_combo", "Preview Combo", show=False),
        Binding("o", "preview_single", "Preview Single", show=False),
        Binding("d", "storage", "Storage", show=False),
        Binding("c", "toggle_config_tab", "Shared Config", show=False),
        Binding("escape", "return_tools", "Maintenance Tools", show=False),
    ]

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action in {"storage", "rescan", "preview_combo", "preview_single", "toggle_config_tab", "open_config_sync"} and isinstance(
            self.app.focused, Input
        ):
            return False
        if action in {"preview_combo", "preview_single"} and self._active_tab != "tools":
            return False
        if action == "return_tools":
            return self._active_tab != "tools"
        return True

    def __init__(self) -> None:
        super().__init__(id="deck-maintenance")
        self._known: list[Path] | None = None
        self._lang = "zh"
        self._active_tab = "tools"
        self._active_tool = "clean"
        self._last_previous: dict | None = None
        self._last_rows: list[dict] | None = None
        self._status_key: str | None = None
        self._status_raw: str | None = None

    @property
    def active_tab(self) -> str:
        return self._active_tab

    def compose(self) -> ComposeResult:
        self._lang = _app_lang(self)
        strings = MAINT[self._lang]
        preview_btn = strings["preview_step_btn"]
        with Horizontal(id="maintenance-subtabs"):
            yield Button(strings["tab_tools"], id="maint-tab-tools", classes="maint-subtab active")
            yield Button(strings["tab_config"], id="maint-tab-config", classes="maint-subtab")
            yield Button("Storage", id="maint-tab-storage", classes="maint-subtab")
        with VerticalScroll(id="maintenance-layout"):
            with Horizontal(id="maintenance-columns"):
                with Vertical(id="maintenance-left"):
                    with Vertical(id="maintenance-scope-card", classes="maintenance-card"):
                        yield Static(strings["scope_title"], id="maintenance-scope-title", classes="card-title")
                        yield Static(_COMPACT_SCOPE_HINT[self._lang], id="maintenance-scope-hint", classes="card-hint")
                        with Horizontal(classes="maintenance-controls"):
                            yield Select(
                                [(strings["all_homes"], "")],
                                value="",
                                allow_blank=False,
                                compact=True,
                                id="maintenance-home",
                            )
                            yield Button(strings["rescan"], id="maintenance-rescan")
                    with Vertical(id="maintenance-tasks-card", classes="maintenance-card"):
                        yield Static(strings["tasks_title"], id="maintenance-combo-title", classes="card-title")
                        yield Static(_COMPACT_COMBO_HINT[self._lang], id="maintenance-combo-hint", classes="card-hint")

                        # Group 1: Cleanup & Space
                        yield Static(strings["group_cleanup"], id="maint-group-cleanup", classes="maint-group-title")
                        with Horizontal(classes="maint-task-row"):
                            yield MarkedCheckbox(
                                op_label("clean", self._lang),
                                compact=True,
                                id="maintenance-step-clean",
                            )
                            yield Button(preview_btn, id="maint-preview-clean", classes="maint-row-preview")
                        with Horizontal(classes="maint-task-row maint-prune-row"):
                            yield Static("·  ", classes="maint-single-marker", markup=False)
                            yield Select(
                                [(op_label(name, self._lang), name) for name in PRUNE_TOOLS],
                                value="prune",
                                allow_blank=False,
                                compact=True,
                                id="maint-prune-mode",
                            )
                            yield Button(preview_btn, id="maint-preview-prune", classes="maint-row-preview")
                        with Horizontal(classes="maint-task-row"):
                            yield MarkedCheckbox(
                                op_label("vacuum", self._lang),
                                compact=True,
                                id="maintenance-step-vacuum",
                            )
                            yield Button(preview_btn, id="maint-preview-vacuum", classes="maint-row-preview")
                        with Horizontal(classes="maint-task-row"):
                            yield Static(
                                _single_task_label("dedup-installs", self._lang),
                                id="maint-label-dedup-installs",
                                classes="maint-task-label",
                                markup=False,
                            )
                            yield Button(preview_btn, id="maint-preview-dedup-installs", classes="maint-row-preview")
                        with Horizontal(classes="maint-task-row maint-history-row"):
                            yield Static(
                                _single_task_label("prune-history", self._lang),
                                id="maint-label-prune-history",
                                classes="maint-task-label",
                                markup=False,
                            )
                            yield Button(
                                strings["history_stats_btn"],
                                id="maint-history-stats",
                                classes="maint-row-action",
                            )
                            yield Button(
                                preview_btn,
                                id="maint-preview-prune-history",
                                classes="maint-row-preview",
                            )

                        # Group 2: Cross-Home Sync & Index
                        yield Static(strings["group_sync"], id="maint-group-sync", classes="maint-group-title")
                        with Horizontal(classes="maint-task-row"):
                            yield MarkedCheckbox(
                                op_label("sync", self._lang),
                                compact=True,
                                id="maintenance-step-sync",
                            )
                            yield Button(preview_btn, id="maint-preview-sync", classes="maint-row-preview")
                        with Horizontal(classes="maint-task-row"):
                            yield MarkedCheckbox(
                                op_label("align", self._lang),
                                compact=True,
                                id="maintenance-step-align",
                            )
                            yield Button(preview_btn, id="maint-preview-align", classes="maint-row-preview")
                        with Vertical(id="maint-full-history-row", classes="maint-sub-row"):
                            yield MarkedCheckbox(
                                strings["history_label"],
                                compact=True,
                                disabled=True,
                                id="maint-full-history",
                            )

                        # Group 3: Recovery
                        yield Static(strings["group_recovery"], id="maint-group-recovery", classes="maint-group-title")
                        with Horizontal(classes="maint-task-row"):
                            yield Static(
                                _single_task_label("recover", self._lang),
                                id="maint-label-recover",
                                classes="maint-task-label",
                                markup=False,
                            )
                            yield Button(preview_btn, id="maint-preview-recover", classes="maint-row-preview")
                        with Vertical(classes="maint-restore-block"):
                            yield Static(
                                _single_task_label("restore-history", self._lang),
                                id="maint-label-restore-history",
                                classes="maint-task-label",
                                markup=False,
                            )
                            with Horizontal(classes="maint-task-row maint-restore-row"):
                                yield Input(
                                    placeholder=strings["history_thread_placeholder"],
                                    id="maintenance-history-thread",
                                )
                                yield Button(
                                    preview_btn,
                                    id="maint-preview-restore-history",
                                    classes="maint-row-preview",
                                )

                        with Horizontal(classes="maintenance-card-actions"):
                            yield Button(
                                strings["preview_combo"].format(count=0),
                                id="maintenance-combine",
                                variant="primary",
                                disabled=True,
                            )
                            yield Button(strings["preview_single"], id="maintenance-preview")
                with Vertical(id="maintenance-right"):
                    with Vertical(id="maintenance-guide-card", classes="maintenance-card"):
                        yield Static(
                            strings["step_guide_title"],
                            id="maintenance-step-guide-title",
                            classes="card-title",
                        )
                        yield Static("", id="maintenance-step-guide-name", classes="step-guide-name", markup=False)
                        yield Static("", id="maintenance-step-guide-body", classes="step-desc", markup=False)
                        yield Static("", id="maintenance-step-guide-cli", classes="plan-cli", markup=False)
                    with Vertical(id="maintenance-summary-card", classes="maintenance-card"):
                        yield Static(strings["summary_title"], id="maintenance-summary-title", classes="card-title")
                        yield Static(strings["summary_empty"], id="maintenance-status")
        yield StoragePanel(id="maintenance-storage")
        yield ConfigPanel(lang=self._lang, id="maintenance-config-panel")

    def on_mount(self) -> None:
        self._lang = _app_lang(self)
        self.query_one(StoragePanel).display = False
        self.query_one(ConfigPanel).display = False
        self._update_size_class(self.app.size.width, self.app.size.height)
        self.apply_language(self._lang)

    def on_resize(self, event: events.Resize) -> None:
        self._update_size_class(event.size.width, event.size.height)

    def _update_size_class(self, width: int, height: int = 30) -> None:
        self.set_class(width < 100, "narrow")
        self.set_class(width < 64, "very-narrow")
        try:
            self.query_one("#maintenance-config-panel", ConfigPanel).update_size_class(width, height)
        except NoMatches:
            pass

    def refresh_page(self) -> None:
        lang = _app_lang(self)
        if lang != self._lang:
            self.apply_language(lang)
        if self._known is None:
            self._load_homes()
        if self._active_tab == "config":
            try:
                self.query_one("#maintenance-config-panel", ConfigPanel).ensure_loaded()
            except NoMatches:
                pass

    def switch_tab(self, tab: str, *, focus: bool = True) -> None:
        if tab not in {"tools", "config", "storage"}:
            return
        self._active_tab = tab
        if not self.is_mounted:
            return
        is_config = tab == "config"
        for name in ("tools", "config", "storage"):
            self.query_one(f"#maint-tab-{name}", Button).set_class(tab == name, "active")
        self.query_one(StoragePanel).display = tab == "storage"
        self.query_one("#maintenance-layout").display = tab == "tools"
        panel = self.query_one("#maintenance-config-panel", ConfigPanel)
        panel.display = is_config
        if is_config:
            panel.update_size_class(self.app.size.width, self.app.size.height)
            panel.apply_language(self._lang)
            panel.ensure_loaded()
        update_footer = getattr(self.app, "_update_shortcut_footer", None)
        if callable(update_footer):
            update_footer()
        if focus:
            if tab == "storage":
                self.call_after_refresh(self.query_one("#storage-scan").focus)
            elif is_config:
                self.call_after_refresh(self._focus_config_panel)
            else:
                self.call_after_refresh(self._focus_tools_panel)

    def _focus_config_panel(self) -> None:
        if self._active_tab != "config" or not self.is_mounted:
            return
        try:
            table = self.query_one("#config-field-table")
            if table.is_on_screen and not table.disabled:
                table.focus()
                return
            self.query_one("#config-refresh").focus()
        except NoMatches:
            pass

    def _focus_tools_panel(self) -> None:
        if self._active_tab != "tools" or not self.is_mounted:
            return
        try:
            home = self.query_one("#maintenance-home")
            # The last rendered frame may still show Config or Storage.
            if self.display and not home.disabled:
                home.focus()
        except NoMatches:
            pass

    def apply_language(self, lang: str) -> None:
        self._lang = normalize_lang(lang)
        if not self.is_mounted:
            return
        strings = MAINT[self._lang]
        preview_btn = strings["preview_step_btn"]
        self.query_one("#maint-tab-tools", Button).label = strings["tab_tools"]
        self.query_one("#maint-tab-config", Button).label = strings["tab_config"]
        self.query_one("#maint-tab-storage", Button).label = "Storage" if self._lang == "en" else "存储分析"
        self.query_one(StoragePanel).apply_language(self._lang)
        self.query_one("#maintenance-scope-title", Static).update(strings["scope_title"])
        self.query_one("#maintenance-scope-hint", Static).update(_COMPACT_SCOPE_HINT[self._lang])
        self.query_one("#maintenance-rescan", Button).label = strings["rescan"]
        self.query_one("#maintenance-combo-title", Static).update(strings["tasks_title"])
        self.query_one("#maintenance-combo-hint", Static).update(_COMPACT_COMBO_HINT[self._lang])
        self.query_one("#maint-group-cleanup", Static).update(strings["group_cleanup"])
        self.query_one("#maint-group-sync", Static).update(strings["group_sync"])
        self.query_one("#maint-group-recovery", Static).update(strings["group_recovery"])
        self.query_one("#maintenance-preview", Button).label = strings["preview_single"]
        self.query_one("#maint-history-stats", Button).label = strings["history_stats_btn"]
        self.query_one("#maintenance-history-thread", Input).placeholder = strings[
            "history_thread_placeholder"
        ]
        self.query_one("#maintenance-step-guide-title", Static).update(strings["step_guide_title"])
        self.query_one("#maintenance-summary-title", Static).update(strings["summary_title"])

        for op in ("dedup-installs", "prune-history", "recover", "restore-history"):
            self.query_one(f"#maint-label-{op}", Static).update(_single_task_label(op, self._lang))
        for btn_id in (
            "#maint-preview-clean",
            "#maint-preview-prune",
            "#maint-preview-vacuum",
            "#maint-preview-dedup-installs",
            "#maint-preview-prune-history",
            "#maint-preview-sync",
            "#maint-preview-align",
            "#maint-preview-recover",
            "#maint-preview-restore-history",
        ):
            self.query_one(btn_id, Button).label = preview_btn

        home_select = self.query_one("#maintenance-home", Select)
        old_home = home_select.value
        home_options = [(strings["all_homes"], "")]
        if self._known:
            home_options.extend((path.name, str(path)) for path in self._known)
        target_home = (
            str(old_home)
            if self._known and old_home in {str(p) for p in self._known}
            else ""
        )
        _refresh_select_options(home_select, home_options, target_home)

        prune_select = self.query_one("#maint-prune-mode", Select)
        old_prune = str(prune_select.value)
        prune_options = [(op_label(name, self._lang), name) for name in PRUNE_TOOLS]
        target_prune = old_prune if old_prune in PRUNE_TOOLS else "prune"
        _refresh_select_options(prune_select, prune_options, target_prune)

        for name in backend.COMBINATION:
            self.query_one(f"#maintenance-step-{name}", Checkbox).label = op_label(name, self._lang)
        self.query_one("#maint-full-history", Checkbox).label = strings["history_label"]

        self._refresh_tools()
        self._render_status()
        try:
            self.query_one("#maintenance-config-panel", ConfigPanel).apply_language(self._lang)
        except NoMatches:
            pass

    def footer_hints(self, lang: str) -> tuple[tuple[str, str, str], ...]:
        norm = normalize_lang(lang)
        if self._active_tab == "config":
            return tuple(MAINT[norm]["config_footer_hints"])
        if self._active_tab == "storage":
            return (("r", "Scan" if norm == "en" else "分析", "r"), ("Esc", "Back" if norm == "en" else "返回", "escape"))
        return tuple(MAINT[norm]["footer_hints"]) + (("d", "Storage" if norm == "en" else "存储分析", "d"),)

    def palette_commands(self, lang: str) -> list[tuple[str, str, Callable[[], object]]]:
        norm = normalize_lang(lang)
        strings = MAINT[norm]
        commands: list[tuple[str, str, Callable[[], object]]] = [
            (*strings["palette_rescan"], self.action_rescan),
            (*strings["palette_combo"], self.action_preview_combo),
            (*strings["palette_single"], self.action_preview_single),
        ]
        if "palette_config_sync" in strings:
            commands.append((*strings["palette_config_sync"], self.action_open_config_sync))
        else:
            title = "Maintenance · Config sync" if norm == "en" else "维护 · 配置同步"
            desc = (
                "Open cross-Home Config Sync dialog (c)"
                if norm == "en"
                else "打开跨 Home 配置同步面板 (c)"
            )
            commands.append((title, desc, self.action_open_config_sync))
        return commands

    def _match_status_key(self, message: str) -> str | None:
        for lang in (self._lang, "zh", "en"):
            strings = MAINT[lang]
            for key in _STATUS_KEYS:
                if strings[key] == message:
                    return key
        return None

    def _summary_in_viewport(self) -> bool:
        try:
            layout = self.query_one("#maintenance-layout", VerticalScroll)
            card = self.query_one("#maintenance-summary-card")
        except NoMatches:
            return True
        if not layout.region.height or not card.region.height:
            return True
        viewport = layout.content_region
        return viewport.y <= card.region.y < viewport.bottom

    def _status(self, message: str) -> None:
        key = self._match_status_key(message)
        if key is not None:
            self._status_key = key
            self._status_raw = None
            rendered = MAINT[self._lang][key]
        else:
            self._status_key = None
            self._status_raw = message
            rendered = message
        try:
            self._render_status()
        except NoMatches:
            pass
        if (
            self.is_mounted
            and not self._summary_in_viewport()
            and self.screen is self.app.screen
            and (key in _WARN_STATUS_KEYS or (key is None and bool(rendered)))
        ):
            self.notify(rendered, severity="warning")

    def _record_rows(self, rows: list[dict]) -> None:
        self._last_rows = rows
        self._status_key = None
        self._status_raw = None
        try:
            self._render_status()
        except NoMatches:
            pass

    def _render_status(self) -> None:
        strings = MAINT[self._lang]
        colors = _theme_colors(self)
        target = self.query_one("#maintenance-status", Static)
        if self._status_key is not None:
            style = (
                colors["warning"]
                if self._status_key in _WARN_STATUS_KEYS
                else colors["info"]
                if self._status_key in {"previewing", "preview_ready", "preview_readonly", "preview_noop"}
                else ""
            )
            target.update(Text(strings[self._status_key], style=style))
            return
        if self._status_raw is not None:
            target.update(Text(self._status_raw))
            return
        if self._last_rows is not None:
            target.update(status_renderable(self._last_rows, lang=self._lang, colors=colors))
            return
        if self._last_previous and self._last_previous.get("steps"):
            heading = Text(strings["last_run_heading"], style=f"bold {colors['info']}")
            heading.append("\n")
            heading.append_text(
                status_renderable(self._last_previous["steps"], lang=self._lang, colors=colors)
            )
            target.update(heading)
            return
        target.update(Text(strings["summary_empty"], style="dim"))

    def _load_homes(self) -> None:
        lang = _app_lang(self)
        strings = MAINT[lang]

        def ready(data) -> None:
            paths, previous = data
            self._known = paths
            self._last_previous = previous
            cur_lang = _app_lang(self)
            cur_strings = MAINT[cur_lang]
            selector = self.query_one("#maintenance-home", Select)
            old = selector.value
            home_options = [
                (cur_strings["all_homes"], ""),
                *((path.name, str(path)) for path in paths),
            ]
            target = str(old) if old in {str(path) for path in paths} else ""
            _refresh_select_options(selector, home_options, target)
            self._refresh_tools()
            if (
                previous
                and previous.get("steps")
                and self._status_key is None
                and self._status_raw is None
                and self._last_rows is None
            ):
                self._render_status()

        def scan(_task):
            backend.check_read_contention(allow_quota=True)
            return backend.homes(), backend.last_run()

        if not submit(self, strings["task_scan"], scan, ready, failed=self._status, lane="read"):
            self._status(strings["task_busy"])

    def action_storage(self) -> None:
        self.switch_tab("storage")

    def action_rescan(self) -> None:
        if self._active_tab == "storage":
            return self.query_one(StoragePanel).scan()
        if self._active_tab == "config":
            try:
                self.query_one("#maintenance-config-panel", ConfigPanel).refresh_snapshot()
            except NoMatches:
                pass
            return
        self._load_homes()

    def action_preview_combo(self) -> None:
        self._run_preview(combo=True)

    def action_preview_single(self, op: str | None = None) -> None:
        if op is not None:
            self._active_tool = op
            self._refresh_tools()
        self._run_preview(combo=False, single_op=op)

    def action_toggle_config_tab(self) -> None:
        self.switch_tab("tools" if self._active_tab == "config" else "config")

    def action_open_config_sync(self) -> None:
        self.switch_tab("config")

    def action_return_tools(self) -> None:
        self.switch_tab("tools")

    def _selected_home(self) -> str | None:
        home = self.query_one("#maintenance-home", Select).value
        return home if isinstance(home, str) and home else None

    def _sync_to_main(self, selected: str | None) -> bool:
        return bool(selected and Path(selected).resolve() == (Path.home() / ".codex").resolve())

    def _checked_combo_ops(self) -> list[str]:
        blocked = self._sync_to_main(self._selected_home())
        return [
            op
            for op in backend.COMBINATION
            if self.query_one(f"#maintenance-step-{op}", Checkbox).value
            and not (op == "sync" and blocked)
        ]

    def _tool_for_widget_id(self, widget_id: str | None) -> str | None:
        if not widget_id:
            return None
        mapping = {
            "maintenance-step-clean": "clean",
            "maint-preview-clean": "clean",
            "maintenance-step-vacuum": "vacuum",
            "maint-preview-vacuum": "vacuum",
            "maint-preview-dedup-installs": "dedup-installs",
            "maint-history-stats": "history-stats",
            "maint-preview-prune-history": "prune-history",
            "maintenance-step-sync": "sync",
            "maint-preview-sync": "sync",
            "maintenance-step-align": "align",
            "maint-preview-align": "align",
            "maint-preview-recover": "recover",
            "maintenance-history-thread": "restore-history",
            "maint-preview-restore-history": "restore-history",
        }
        if widget_id in mapping:
            return mapping[widget_id]
        if widget_id in {"maint-prune-mode", "maint-preview-prune"}:
            return str(self.query_one("#maint-prune-mode", Select).value)
        return None

    def _render_step_guide(self, selected_home: str | None, blocked: bool) -> None:
        strings = MAINT[self._lang]
        colors = _theme_colors(self)
        op = self._active_tool
        self.query_one("#maintenance-step-guide-name", Static).update(op_label(op, self._lang))

        body = Text()
        if op == "sync" and blocked:
            body.append(strings["sync_main"], style=colors["warning"])
            body.append("\n")
        elif op == "restore-history" and not selected_home:
            body.append(strings["history_restore_scope"], style=colors["warning"])
            body.append("\n")
        elif op in PRUNE_TOOLS:
            body.append(prune_hint(self._lang, bool(selected_home)), style="dim")
            body.append("\n")
        body.append(op_description(op, self._lang))

        if op in _HISTORY_CACHE_TOOLS:
            safety_key, safety_color = "step_guide_safety_history", colors["info"]
        elif op in PRUNE_TOOLS:
            safety_key, safety_color = "step_guide_safety_prune", colors["warning"]
        elif op in {"sync", "align"}:
            safety_key, safety_color = "step_guide_safety_sync", colors["warning"]
        elif op in {"clean", "vacuum"}:
            safety_key, safety_color = "step_guide_safety_combo", colors["info"]
        else:
            safety_key, safety_color = "step_guide_safety_default", colors["info"]
        body.append("\n")
        body.append(strings[safety_key], style=safety_color)
        self.query_one("#maintenance-step-guide-body", Static).update(body)

        history_checked = self.query_one("#maint-full-history", Checkbox).value
        step: dict[str, object] = {"op": op, "home": selected_home}
        if op in {"sync", "align"} and history_checked:
            step["history"] = True
        if op == "restore-history":
            raw_uuid = self.query_one("#maintenance-history-thread", Input).value.strip()
            if raw_uuid:
                try:
                    step["thread"] = str(UUID(raw_uuid))
                except ValueError:
                    pass
        cli_widget = self.query_one("#maintenance-step-guide-cli", Static)
        try:
            preview_cli, exec_cli = backend.cli_commands(step)
            cli_lines = [f"{strings['cli_preview_prefix']}: $ {preview_cli}"]
            if exec_cli:
                cli_lines.append(f"{strings['cli_exec_prefix']}: $ {exec_cli}")
            cli_widget.update("\n".join(cli_lines))
        except ValueError:
            cli_widget.update(
                strings["sync_main"]
                if op == "sync" and blocked
                else strings["step_guide_cli_pending"]
            )

    def _refresh_tools(self) -> None:
        selected_home = self._selected_home()
        blocked = self._sync_to_main(selected_home)
        strings = MAINT[self._lang]

        sync_cb = self.query_one("#maintenance-step-sync", Checkbox)
        align_cb = self.query_one("#maintenance-step-align", Checkbox)
        sync_cb.disabled = blocked
        self.query_one("#maint-preview-sync", Button).disabled = blocked

        sync_active = not blocked and (sync_cb.value or self._active_tool == "sync")
        align_active = align_cb.value or self._active_tool == "align"
        history_cb = self.query_one("#maint-full-history", Checkbox)
        if sync_active or align_active:
            history_cb.disabled = False
        else:
            if history_cb.value:
                with history_cb.prevent(Checkbox.Changed):
                    history_cb.value = False
            history_cb.disabled = True

        checked_steps = self._checked_combo_ops()
        combine_btn = self.query_one("#maintenance-combine", Button)
        combine_btn.label = strings["preview_combo"].format(count=len(checked_steps))
        combine_btn.disabled = len(checked_steps) == 0

        self.query_one("#maint-preview-restore-history", Button).disabled = not selected_home
        restore_needs_home = self._active_tool == "restore-history" and not selected_home
        sync_needs_sub = self._active_tool == "sync" and blocked
        self.query_one("#maintenance-preview", Button).disabled = (
            sync_needs_sub or restore_needs_home
        )

        self._render_step_guide(selected_home, blocked)

    @on(events.DescendantFocus)
    def _on_descendant_focus(self, event: events.DescendantFocus) -> None:
        tool = self._tool_for_widget_id(event.widget.id)
        if tool is not None and tool != self._active_tool:
            self._active_tool = tool
            self._refresh_tools()

    @on(Checkbox.Changed)
    def _on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        cid = event.checkbox.id or ""
        if cid.startswith("maintenance-step-"):
            self._active_tool = cid.removeprefix("maintenance-step-")
        if cid.startswith("maintenance-step-") or cid == "maint-full-history":
            self._refresh_tools()

    @on(Select.Changed)
    def tools_changed(self, event: Select.Changed) -> None:
        if event.select.id == "maint-prune-mode" and isinstance(event.value, str):
            self._active_tool = event.value
            self._refresh_tools()
            return
        if event.select.id == "maintenance-home" and event.value is not Select.NULL:
            self._refresh_tools()

    @on(Input.Changed, "#maintenance-history-thread")
    def _history_thread_changed(self, _event: Input.Changed) -> None:
        if self._active_tool != "restore-history":
            self._active_tool = "restore-history"
        self._refresh_tools()

    @on(Input.Submitted, "#maintenance-history-thread")
    def _history_thread_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self._active_tool = "restore-history"
        self._refresh_tools()
        self._run_preview(combo=False, single_op="restore-history")

    @on(Button.Pressed)
    def choose(self, event: Button.Pressed) -> None:
        name = event.button.id or ""
        if name.startswith("maint-tab-"):
            event.stop()
            self.switch_tab(name.removeprefix("maint-tab-"))
            return
        if name == "maintenance-rescan":
            self.action_rescan()
            return
        if name == "maintenance-combine":
            self._run_preview(combo=True)
            return
        if name == "maintenance-preview":
            self._run_preview(combo=False)
            return
        if name == "maint-history-stats":
            self._active_tool = "history-stats"
            self._refresh_tools()
            self._run_preview(combo=False, single_op="history-stats")
            return
        if name == "maint-preview-prune":
            prune_op = str(self.query_one("#maint-prune-mode", Select).value)
            self._active_tool = prune_op
            self._refresh_tools()
            self._run_preview(combo=False, single_op=prune_op)
            return
        if name.startswith("maint-preview-"):
            tool = name.removeprefix("maint-preview-")
            if tool in SINGLE_TOOLS:
                self._active_tool = tool
                self._refresh_tools()
                self._run_preview(combo=False, single_op=tool)

    def _run_preview(self, *, combo: bool, single_op: str | None = None) -> None:
        lang = _app_lang(self)
        strings = MAINT[lang]
        selected = self._selected_home()
        sync_blocked = self._sync_to_main(selected)
        history = self.query_one("#maint-full-history", Checkbox).value
        if combo:
            names = [
                op
                for op in backend.COMBINATION
                if self.query_one(f"#maintenance-step-{op}", Checkbox).value
            ]
            skipped_sync = sync_blocked and "sync" in names
            if skipped_sync:
                names.remove("sync")
            if not names:
                self._status(strings["sync_main" if skipped_sync else "select_step"])
                return
        else:
            operation = single_op or self._active_tool
            if operation == "sync" and sync_blocked:
                self._status(strings["sync_main"])
                return
            names = [operation]
        steps = [{"op": op, "home": selected} for op in names]
        if names == ["restore-history"]:
            value = self.query_one("#maintenance-history-thread", Input).value
            try:
                thread = str(UUID(value.strip()))
            except ValueError:
                thread = None
            if not selected or not thread:
                self._status(strings["history_restore_scope"])
                return
            steps[0]["thread"] = thread
        for step in steps:
            if step["op"] in {"sync", "align"}:
                step["history"] = history

        def refreshed() -> None:
            self._last_previous = backend.last_run()

        present_plans(
            self,
            steps,
            self._status,
            refreshed=refreshed,
            on_rows=self._record_rows,
            combo=combo,
        )
