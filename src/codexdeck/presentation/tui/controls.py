"""CodexDeck-owned shortcut reference, live-apply settings, and unified contextual footer."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from rich.cells import cell_len
from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.command import DiscoveryHit, Hit, Hits, Provider
from textual.containers import Container, Horizontal, Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.reactive import reactive
from textual.screen import ModalScreen
from textual.widgets import Label, Select, Static, Switch

from codexdeck.preferences import CodexDeckPreferences
from codexdeck.presentation.tui.i18n import normalize_language, t
from codexdeck.presentation.tui.theme import STATE_COLORS, THEME_ORDER, state_colors
from codexdeck.utils import operator_text


@dataclass(frozen=True)
class ShortcutSpec:
    """One application shortcut and its bilingual documentation."""

    key: str
    action: str
    label: str
    section: str
    detail_zh: str
    detail_en: str
    show: bool = False

    def detail(self, language: str = "zh") -> str:
        return self.detail_en if normalize_language(language) == "en" else self.detail_zh


SHORTCUTS = (
    ShortcutSpec(
        "q",
        "request_quit",
        "q",
        "system",
        "退出 CodexDeck，返回原来的终端。",
        "Quit CodexDeck and return to your terminal.",
        True,
    ),
    ShortcutSpec(
        "ctrl+c",
        "request_quit",
        "Ctrl+C",
        "system",
        "立即退出 CodexDeck；作用与 q 相同，用于终端中的通用中断习惯。",
        "Exit CodexDeck immediately (same as q).",
    ),
    ShortcutSpec(
        "question_mark",
        "help",
        "?",
        "system",
        "打开这份 CodexDeck 控制说明；面板中再次按 ?、Esc、Enter 或 q 关闭。",
        "Open this Control Reference; press ?, Esc, Enter, or q to close.",
        True,
    ),
    ShortcutSpec(
        "s",
        "settings",
        "s",
        "system",
        "打开 CodexDeck 设置中心（语言、主题与偏好实时生效）。",
        "Open CodexDeck Settings (language, theme, preferences with live-apply).",
        True,
    ),
    ShortcutSpec(
        "slash",
        "search",
        "/",
        "search",
        "筛选会话列表，或在 命令输出 中搜索当前进程输出。",
        "Filter session list or search inside current process output.",
        True,
    ),
    ShortcutSpec(
        "r",
        "sample_now",
        "r",
        "system",
        "立即执行完整采样，刷新会话与后台命令状态。",
        "Run an immediate full sample across sessions and processes.",
        True,
    ),
    ShortcutSpec(
        "g",
        "toggle_grouped",
        "g",
        "view",
        "在按真实工作区分组和扁平会话列表之间切换。",
        "Toggle between workspace-grouped and flat session lists.",
        True,
    ),
    ShortcutSpec(
        "h",
        "toggle_hidden",
        "h",
        "view",
        "切换仅活跃会话和全部会话（包含已退出或后台会话）。",
        "Toggle active-only vs all sessions (including exited or background).",
        True,
    ),
    ShortcutSpec(
        "exclamation_mark",
        "next_anomaly",
        "!",
        "navigation",
        "跳转到下一个需要处理或异常的会话。",
        "Jump to the next session needing attention or recovery.",
        True,
    ),
    ShortcutSpec(
        "right_square_bracket",
        "next_anomaly",
        "]",
        "navigation",
        "独立监控模式下跳转到下一个待处理会话（与 ! 相同；管理面板中用于右切页）。",
        "Next pending session in standalone monitor (same as !; switches page in Dashboard).",
        False,
    ),
    ShortcutSpec(
        "y",
        "copy_location",
        "y",
        "navigation",
        "通过 OSC 52 复制选中会话的目录路径与源终端定位（PID / TTY / tmux）。",
        "Copy selected session cwd and source terminal clues via OSC 52.",
        True,
    ),
    ShortcutSpec(
        "space",
        "toggle_agents",
        "Space",
        "navigation",
        "展开或收起会话的子代理。",
        "Expand or collapse subagents for the highlighted session.",
    ),
    ShortcutSpec(
        "1",
        "show_tab('activity')",
        "1",
        "view",
        "查看任务动态时间线。",
        "Switch to the Activity timeline tab.",
    ),
    ShortcutSpec(
        "2",
        "show_tab('terminal')",
        "2",
        "view",
        "打开运行中后台任务的只读 命令输出。",
        "Switch to the read-only Output tab.",
    ),
    ShortcutSpec(
        "3",
        "show_tab('terminal')",
        "3",
        "view",
        "兼容快捷键：打开当前运行后台任务的只读终端输出。",
        "Compatibility alias for opening the read-only Output tab.",
    ),
    ShortcutSpec(
        "f",
        "toggle_follow",
        "f",
        "search",
        "开关 动态 与 命令输出 自动跟随；离开末尾后需先滚动到底部再开启。",
        "Toggle auto-follow for Activity and Output (scroll to bottom first to re-enable).",
        True,
    ),
    ShortcutSpec(
        "n",
        "next_match",
        "n",
        "search",
        "命令输出 搜索时跳到下一个匹配，抵达末项后循环。",
        "Jump to next match in Output search (wraps around).",
    ),
    ShortcutSpec(
        "shift+n",
        "previous_match",
        "Shift+N",
        "search",
        "命令输出 搜索时跳到上一个匹配。",
        "Jump to previous match in Output search.",
    ),
    ShortcutSpec(
        "j",
        "cursor_down",
        "j",
        "navigation",
        "向下移动选择；日志获得焦点时向下滚动。",
        "Move selection down, or scroll down when a log pane is focused.",
    ),
    ShortcutSpec(
        "k",
        "cursor_up",
        "k",
        "navigation",
        "向上移动选择；日志获得焦点时向上滚动。",
        "Move selection up, or scroll up when a log pane is focused.",
    ),
    ShortcutSpec(
        "escape",
        "back",
        "Esc",
        "navigation",
        "取消搜索、退出放大、从终端输出返回任务列表，或在窄屏返回会话列表。",
        "Cancel search, exit zoom, return to terminal list, or go back in narrow layout.",
    ),
    ShortcutSpec(
        "z",
        "toggle_zoom",
        "z",
        "view",
        "放大当前会话列表或详情面板；再次按 z 或 Esc 恢复。",
        "Zoom focused Sessions or Inspector panel; press z or Esc to restore.",
        True,
    ),
)


APP_BINDINGS = [Binding(spec.key, spec.action, spec.label, show=spec.show) for spec in SHORTCUTS]

BINDING_KEY_LABELS = {
    "question_mark": "?",
    "slash": "/",
    "right_square_bracket": "]",
    "exclamation_mark": "!",
    "space": "Space",
    "shift+n": "Shift+N",
    "ctrl+c": "Ctrl+C",
    "escape": "Esc",
}


def binding_key_label(key: str) -> str:
    return BINDING_KEY_LABELS.get(key, key)


REFERENCE_EXTRAS = (
    ShortcutSpec(
        "up_down",
        "",
        "↑ / ↓",
        "navigation",
        "与 j / k 相同，用于移动选择或滚动当前日志。",
        "Same as j / k: move selection or scroll active log.",
    ),
    ShortcutSpec(
        "enter",
        "",
        "Enter",
        "navigation",
        "展开工作区、进入窄屏详情，或从终端任务列表进入输出。",
        "Toggle workspace, open narrow detail view, or open selected task output.",
    ),
    ShortcutSpec(
        "tab",
        "",
        "Tab",
        "navigation",
        "移动到下一个可操作区域；Shift+Tab 反向移动。",
        "Move focus to next pane; Shift+Tab moves backward.",
    ),
    ShortcutSpec(
        "page",
        "",
        "PgUp/PgDn",
        "navigation",
        "按页滚动当前列表或日志；Home/End 跳到首尾。",
        "Page scroll active list or log; Home/End jump to top/bottom.",
    ),
    ShortcutSpec(
        "ctrl+p",
        "command_palette",
        "Ctrl+P",
        "system",
        "打开双语命令面板，模糊搜索并直达任意操作。",
        "Open bilingual Command Palette to search and run actions.",
    ),
)

REFERENCE_ORDER = {
    "navigation": ("↑ / ↓", "j", "k", "Enter", "Tab", "Esc", "!", "]", "y", "Space", "PgUp/PgDn"),
    "view": ("1", "2", "3", "g", "h", "z"),
    "search": ("/", "f", "n", "Shift+N"),
    "system": ("Ctrl+P", "r", "s", "?", "q", "Ctrl+C"),
}

SECTION_TITLES = {
    "zh": {
        "navigation": "导航与定位",
        "view": "视图与标签",
        "search": "搜索与跟随",
        "system": "系统与面板",
    },
    "en": {
        "navigation": "Navigation & Location",
        "view": "Views & Tabs",
        "search": "Search & Follow",
        "system": "System & Panels",
    },
}

RETURN_ROWS = {
    "zh": (
        ("tmux", "在原来的 tmux 窗口中查看对应 pane 与 PID。"),
        ("VS Code", "在 Remote 窗口的终端列表中核对 TTY 与 PID。"),
        ("普通终端", "用 TTY 与 PID 匹配原窗口或标签页。"),
        ("SSH", "回到对应连接，核对 SSH_TTY、TTY 与 PID。"),
        ("线索不足", "按工作目录、当前 cwd 和 PID 手工核对，不推测 pane 归属。"),
    ),
    "en": (
        ("tmux", "Locate the matching tmux pane and verify PID."),
        ("VS Code", "Match TTY and PID in the VS Code terminal list."),
        ("Terminal", "Match the window or tab by TTY and PID."),
        ("SSH", "Return to the SSH session and check SSH_TTY, TTY, and PID."),
        ("Limited", "Verify manually by workspace cwd and PID; never guesses pane ownership."),
    ),
}


def reference_specs(section: str) -> tuple[ShortcutSpec, ...]:
    """Return controls in the order users encounter them in the interface."""

    available = {
        spec.label: spec for spec in (*SHORTCUTS, *REFERENCE_EXTRAS) if spec.section == section
    }
    return tuple(available[label] for label in REFERENCE_ORDER[section])


def build_control_sections(
    language: str = "zh",
) -> tuple[tuple[str, tuple[tuple[str, str], ...]], ...]:
    """Build grouped (key, description) sections for ControlsScreen."""

    lang = normalize_language(language)
    sections: list[tuple[str, tuple[tuple[str, str], ...]]] = []
    for section_key in ("navigation", "view", "search", "system"):
        title = SECTION_TITLES[lang][section_key]
        rows = tuple((spec.label, spec.detail(lang)) for spec in reference_specs(section_key))
        sections.append((title, rows))
    sections.append((t("controls.return_title", lang), RETURN_ROWS[lang]))
    return tuple(sections)


def keyboard_reference(language: str = "zh") -> str:
    """Build the detailed control reference from the binding source of truth."""

    lang = normalize_language(language)
    lines = ["CODEXDECK CONTROLS", ""]
    for title, rows in build_control_sections(lang):
        lines.append(title)
        for key_label, detail in rows:
            lines.append(f"  {key_label:<10} {detail}")
        lines.append("")
    lines.append(t("controls.readonly_note", lang))
    return "\n".join(lines).rstrip()


def footer_hints(
    context: str,
    language: str = "zh",
    *,
    has_sessions: bool = True,
) -> tuple[tuple[str, str, str], ...]:
    lang = normalize_language(language)
    pending = ("!", t("footer.hint_pending", lang), "exclamation_mark")
    back = ("Esc", t("footer.hint_back", lang), "escape")
    copy_loc = ("y", t("footer.hint_copy", lang), "y")
    nav_hints: list[tuple[str, str, str]] = []
    if has_sessions:
        nav_hints.append(("Enter", t("footer.hint_open", lang), "enter"))
    nav_hints.extend([
        pending,
        copy_loc,
        ("↑↓", t("footer.hint_select", lang), "down"),
        ("/", t("footer.hint_search", lang), "slash"),
        ("Ctrl+P", t("footer.hint_palette", lang), "ctrl+p"),
        ("s", t("footer.hint_settings", lang), "s"),
        ("?", t("footer.hint_help", lang), "question_mark"),
    ])
    mapping = {
        "navigation": tuple(nav_hints),
        "activity": (
            ("2", t("footer.hint_terminal", lang), "2"),
            pending,
            copy_loc,
            ("jk", t("footer.hint_scroll", lang), "j"),
            ("f", t("footer.hint_follow", lang), "f"),
            ("z", t("footer.hint_zoom", lang), "z"),
            ("?", t("footer.hint_help", lang), "question_mark"),
        ),
        "terminal-list": (
            ("Enter", t("footer.hint_output", lang), "enter"),
            pending,
            ("↑↓", t("footer.hint_tasks", lang), "down"),
            ("/", t("footer.hint_search", lang), "slash"),
            ("f", t("footer.hint_follow", lang), "f"),
            ("z", t("footer.hint_zoom", lang), "z"),
            ("?", t("footer.hint_help", lang), "question_mark"),
        ),
        "terminal-output": (
            back,
            pending,
            ("/", t("footer.hint_search", lang), "slash"),
            ("n/N", t("footer.hint_match", lang), "n"),
            ("jk", t("footer.hint_scroll", lang), "j"),
            ("f", t("footer.hint_follow", lang), "f"),
            ("?", t("footer.hint_help", lang), "question_mark"),
        ),
        "search": (
            ("Enter", t("footer.hint_confirm", lang), "enter"),
            back,
            ("Tab", t("footer.hint_focus", lang), "tab"),
        ),
    }
    return mapping.get(context, mapping["navigation"])


def footer_mode_label(context: str, language: str = "zh") -> str:
    lang = normalize_language(language)
    key = {
        "navigation": "footer.mode_navigation",
        "activity": "footer.mode_activity",
        "terminal-list": "footer.mode_terminal_list",
        "terminal-output": "footer.mode_terminal_output",
        "search": "footer.mode_search",
    }.get(context)
    return t(key, lang) if key else "CODEXDECK"


class DeckCommandProvider(Provider):
    """Bilingual command palette provider backed by app.deck_palette_commands()."""

    def _commands(self) -> list[tuple[str, str, Callable[[], object]]]:
        provider = getattr(self.app, "deck_palette_commands", None)
        if callable(provider):
            return list(provider())
        return []

    async def discover(self) -> Hits:
        for title, help_text, callback in self._commands():
            yield DiscoveryHit(title, callback, help=help_text)

    async def search(self, query: str) -> Hits:
        matcher = self.matcher(query)
        for title, help_text, callback in self._commands():
            score = matcher.match(title)
            if score > 0:
                yield Hit(score, matcher.highlight(title), callback, help=help_text)
                continue
            if help_text:
                help_score = matcher.match(help_text)
                if help_score > 0:
                    yield Hit(help_score * 0.7, title, callback, help=help_text)


def build_f1_palette_commands(app: Any) -> list[tuple[str, str, Callable[[], object]]]:
    """Build bilingual F1-only monitor palette commands for a CodexDeckApp instance."""

    lang = normalize_language(getattr(app, "language", "zh"))
    return [
        (t("palette.next_anomaly", lang), t("palette.next_anomaly_help", lang), app.action_next_anomaly),
        (t("palette.copy_location", lang), t("palette.copy_location_help", lang), app.action_copy_location),
        (t("palette.tab_activity", lang), t("palette.tab_activity_help", lang), lambda: app.action_show_tab("activity")),
        (t("palette.tab_terminal", lang), t("palette.tab_terminal_help", lang), lambda: app.action_show_tab("terminal")),
        (t("palette.search", lang), t("palette.search_help", lang), app.action_search),
        (t("palette.toggle_grouped", lang), t("palette.toggle_grouped_help", lang), app.action_toggle_grouped),
        (t("palette.toggle_hidden", lang), t("palette.toggle_hidden_help", lang), app.action_toggle_hidden),
        (t("palette.toggle_follow", lang), t("palette.toggle_follow_help", lang), app.action_toggle_follow),
        (t("palette.toggle_zoom", lang), t("palette.toggle_zoom_help", lang), app.action_toggle_zoom),
        (t("palette.sample_now", lang), t("palette.sample_now_help", lang), app.action_sample_now),
    ]


def build_global_palette_commands(app: Any) -> list[tuple[str, str, Callable[[], object]]]:
    """Build bilingual truly global palette commands shared across all pages."""

    lang = normalize_language(getattr(app, "language", "zh"))
    return [
        (t("palette.settings", lang), t("palette.settings_help", lang), app.action_settings),
        (t("palette.help", lang), t("palette.help_help", lang), app.action_help),
        (t("palette.toggle_language", lang), t("palette.toggle_language_help", lang), app.action_toggle_language),
        (t("palette.quit", lang), t("palette.quit_help", lang), app.action_request_quit),
    ]


def build_monitor_palette_commands(app: Any) -> list[tuple[str, str, Callable[[], object]]]:
    """Build bilingual base-monitor palette commands for a CodexDeckApp instance."""

    return [
        *build_f1_palette_commands(app),
        *build_global_palette_commands(app),
    ]


class ShortcutKey(Static):
    """One clickable footer shortcut."""

    ALLOW_SELECT = False

    def __init__(
        self,
        key: str,
        description: str,
        trigger: str,
        *,
        classes: str = "",
        direct_action: str | None = None,
    ) -> None:
        super().__init__(classes=f"shortcut-key {classes}".strip())
        self.key = key
        self.description = description
        self.trigger = trigger
        self.direct_action = direct_action
        self.tooltip = f"{key} · {description}"

    def render(self) -> Text:
        colors = (
            state_colors(self.app.current_theme.dark, self.app.current_theme.name)
            if self.is_mounted
            else STATE_COLORS
        )
        label = Text()
        label.append(f"{self.key} ", style=f"bold {colors['text']}")
        label.append(self.description, style=colors["muted"])
        return label

    def on_mouse_down(self) -> None:
        if self.direct_action:
            handler = getattr(self.app, self.direct_action, None)
            if callable(handler):
                handler()
                return
        self.app.simulate_key(self.trigger)


class ShortcutFooter(Horizontal):
    """Unified 1-row contextual shortcut and status footer shared across all pages."""

    ALLOW_SELECT = False
    context = reactive("navigation")
    width_budget = reactive(80)
    back_available = reactive(False)
    has_sessions = reactive(True)

    def __init__(self, *, id: str | None = None) -> None:
        super().__init__(id=id)
        self._custom_mode: str = ""
        self._custom_hints: tuple[tuple[str, str, str], ...] = ()
        self._custom_quit_label: str | None = None
        self._is_custom: bool = False
        self._language: str = "zh"
        self._status_text: str = ""
        self._status_budget: int = 0

    def _current_language(self) -> str:
        if self.is_mounted:
            return normalize_language(getattr(self.app, "language", self._language))
        return self._language

    def compose(self) -> ComposeResult:
        lang = self._current_language()
        if self._is_custom:
            mode = self._custom_mode or "CODEXDECK"
            hints = self._custom_hints
            quit_label = self._custom_quit_label or t("footer.quit", lang)
        else:
            mode = footer_mode_label(self.context, lang)
            hints = footer_hints(self.context, lang, has_sessions=self.has_sessions)
            back_hint = ("Esc", t("footer.hint_back", lang), "escape")
            if self.back_available and back_hint not in hints:
                hints = (back_hint, *hints)
            quit_label = t("footer.quit", lang)

        yield Static(mode, classes="shortcut-mode")
        quit_text = f"q {quit_label}"
        reserved_status = 14 if self._status_text and self.width_budget >= 68 else 0
        remaining = (
            self.width_budget
            - (cell_len(mode) + 2)
            - (cell_len(quit_text) + 2)
            - reserved_status
        )
        for key, description, trigger in hints:
            required = cell_len(f"{key} {description}") + 2
            if required <= remaining:
                yield ShortcutKey(key, description, trigger)
                remaining -= required
        raw_budget = max(0, remaining + reserved_status - 2)
        self._status_budget = raw_budget if raw_budget >= 4 else 0
        status_rendered = self._fit_status(self._status_text)
        status_classes = "shortcut-status"
        if self._status_budget < 4:
            status_classes += " status-empty"
        elif status_rendered.startswith("· "):
            status_classes += " status-follow"
        yield Static(status_rendered, id="shortcut-status", classes=status_classes)
        yield ShortcutKey(
            "q",
            quit_label,
            "q",
            classes="shortcut-quit",
            direct_action="action_request_quit",
        )

    def _fit_status(self, status_text: str) -> str:
        if not status_text or self._status_budget < 4:
            return ""
        if cell_len(status_text) <= self._status_budget:
            return status_text
        if self._status_budget < 8:
            return ""
        return operator_text(status_text, max_cells=self._status_budget)

    def set_status(self, status_text: str) -> None:
        if status_text == self._status_text:
            return
        self._status_text = status_text
        if not self.is_mounted:
            return
        try:
            widget = self.query_one("#shortcut-status", Static)
        except NoMatches:
            return
        rendered = self._fit_status(status_text)
        widget.set_class(rendered.startswith("· "), "status-follow")
        widget.update(rendered)

    def show_context(
        self,
        context: str,
        *,
        width: int,
        back_available: bool,
        status_text: str = "",
        has_sessions: bool = True,
    ) -> None:
        lang = self._current_language()
        need_recompose = (
            self._is_custom
            or self._language != lang
            or self.context != context
            or self.width_budget != width
            or self.back_available != back_available
            or self.has_sessions != has_sessions
        )
        self._is_custom = False
        self._language = lang
        if status_text:
            self._status_text = status_text
        if need_recompose:
            self._status_text = status_text
            self.context = context
            self.width_budget = width
            self.back_available = back_available
            self.has_sessions = has_sessions
            if self.is_mounted:
                self.refresh(recompose=True)
        else:
            self.set_status(status_text)

    def show_custom_context(
        self,
        mode_label: str,
        hints: Sequence[tuple[str, str, str]],
        *,
        width: int,
        status_text: str = "",
        quit_label: str | None = None,
    ) -> None:
        lang = self._current_language()
        normalized_hints = tuple(hints)
        need_recompose = (
            not self._is_custom
            or self._language != lang
            or self._custom_mode != mode_label
            or self._custom_hints != normalized_hints
            or self._custom_quit_label != quit_label
            or self.width_budget != width
        )
        self._is_custom = True
        self._language = lang
        self._custom_mode = mode_label
        self._custom_hints = normalized_hints
        self._custom_quit_label = quit_label
        if need_recompose:
            self._status_text = status_text
            self.width_budget = width
            if self.is_mounted:
                self.refresh(recompose=True)
        else:
            self.set_status(status_text)


class ControlsScroll(VerticalScroll):
    """Keyboard-scrollable body for the control reference."""

    can_focus = True
    BINDINGS = [
        Binding("j", "scroll_down", "向下", show=False),
        Binding("k", "scroll_up", "向上", show=False),
    ]


class ControlSection(Vertical):
    """A visually grouped set of keyboard actions."""

    def __init__(self, title: str, rows: Sequence[tuple[str, str]]) -> None:
        super().__init__(classes="control-section")
        self.section_title = title
        self.rows = tuple(rows)

    def compose(self) -> ComposeResult:
        yield Static(self.section_title, classes="control-section-title")
        for key_label, detail in self.rows:
            with Horizontal(classes="control-row"):
                yield Static(key_label, classes="control-key")
                yield Static(detail, classes="control-detail")


class ControlsScreen(ModalScreen[None]):
    """Detailed CodexDeck-specific keyboard and runtime reference."""

    BINDINGS = [Binding("escape,question_mark,enter,q", "dismiss", "关闭")]

    def __init__(
        self,
        *,
        version: str,
        language: str | None = None,
        title: str | None = None,
        subtitle: str | None = None,
        sections: Sequence[tuple[str, Sequence[tuple[str, str]]]] | None = None,
        prepend_sections: Sequence[tuple[str, Sequence[tuple[str, str]]]] | None = None,
    ) -> None:
        super().__init__()
        self.version = version
        self._language = language
        self._custom_title = title
        self._custom_subtitle = subtitle
        self._custom_sections = sections
        self._prepend_sections = prepend_sections

    def _effective_language(self) -> str:
        if self._language is not None:
            return normalize_language(self._language)
        return normalize_language(getattr(self.app, "language", "zh"))

    def compose(self) -> ComposeResult:
        lang = self._effective_language()
        base_sections = (
            self._custom_sections
            if self._custom_sections is not None
            else build_control_sections(lang)
        )
        sections = (
            (*self._prepend_sections, *base_sections)
            if self._prepend_sections
            else base_sections
        )
        with Container(id="controls-dialog"):
            with Horizontal(id="controls-header"):
                yield Label(t("app.brand", lang), id="controls-brand")
                yield Label(self._custom_title or t("controls.title", lang), id="controls-title")
                yield Label(f"v{self.version}", id="controls-version")
            yield Static(
                self._custom_subtitle or t("controls.subtitle", lang),
                id="controls-subtitle",
            )
            with ControlsScroll(id="controls-scroll"):
                for section_title, rows in sections:
                    yield ControlSection(section_title, rows)
                if self._custom_sections is None:
                    yield Static(t("controls.readonly_note", lang), id="controls-readonly-note")
            with Horizontal(id="controls-hint"):
                yield Label(t("controls.scroll_hint", lang), classes="controls-hint-left")
                yield Label(t("controls.close_hint", lang), classes="controls-hint-right")

    def on_mount(self) -> None:
        self._update_size_class(self.app.size.width)
        self.query_one(ControlsScroll).focus()

    def on_resize(self, event: events.Resize) -> None:
        self._update_size_class(event.size.width)

    def _update_size_class(self, width: int) -> None:
        self.set_class(width < 72, "narrow")
        default_screen = getattr(self.app, "default_screen", None)
        self.set_class(
            bool(default_screen is not None and default_screen.has_class("monochrome")),
            "monochrome",
        )


class SettingsScreen(ModalScreen[CodexDeckPreferences]):
    """Live-apply persistent settings surface for CodexDeck-owned preferences."""

    BINDINGS = [
        Binding("escape,q", "close", "关闭"),
    ]

    def __init__(
        self,
        *,
        preferences: CodexDeckPreferences,
        version: str,
        on_change: Callable[[CodexDeckPreferences], str | None] | None = None,
    ) -> None:
        super().__init__()
        self.preferences = preferences
        self.version = version
        self._on_change = on_change
        self._suppress_events = False
        self._last_save_error = ""

    @staticmethod
    def _theme_options(language: str) -> list[tuple[str, str]]:
        return [(t(f"theme.{name}", language), name) for name in THEME_ORDER]

    def compose(self) -> ComposeResult:
        lang = normalize_language(self.preferences.language)
        with Container(id="settings-dialog"):
            with Horizontal(id="settings-header"):
                yield Label(t("app.brand", lang), id="settings-brand")
                yield Label(t("settings.title", lang), id="settings-title")
                yield Label(f"v{self.version}", id="settings-version")
            yield Static(t("settings.subtitle", lang), id="settings-subtitle")
            with VerticalScroll(id="settings-scroll"):
                yield Static(
                    t("settings.section_language", lang),
                    id="settings-sec-language",
                    classes="setting-section",
                )
                with Horizontal(classes="setting-row"):
                    with Vertical(classes="setting-copy"):
                        yield Static(
                            t("settings.label_language", lang),
                            id="settings-lbl-language",
                            classes="setting-label",
                        )
                        yield Static(
                            t("settings.detail_language", lang),
                            id="settings-det-language",
                            classes="setting-detail",
                        )
                    yield Select(
                        (("中文", "zh"), ("English", "en")),
                        value=lang,
                        allow_blank=False,
                        id="language-select",
                    )
                with Horizontal(classes="setting-row"):
                    with Vertical(classes="setting-copy"):
                        yield Static(
                            t("settings.label_theme", lang),
                            id="settings-lbl-theme",
                            classes="setting-label",
                        )
                        yield Static(
                            t("settings.detail_theme", lang),
                            id="settings-det-theme",
                            classes="setting-detail",
                        )
                    yield Select(
                        self._theme_options(lang),
                        value=self.preferences.theme,
                        allow_blank=False,
                        id="theme-select",
                    )
                yield Static(
                    t("settings.section_startup", lang),
                    id="settings-sec-startup",
                    classes="setting-section",
                )
                yield self._switch_row(
                    "startup",
                    t("settings.label_startup", lang),
                    t("settings.detail_startup", lang),
                    "startup-animation-switch",
                    self.preferences.startup_animation,
                    lang,
                )
                yield Static(
                    t("settings.section_view", lang),
                    id="settings-sec-view",
                    classes="setting-section",
                )
                yield self._switch_row(
                    "grouped",
                    t("settings.label_grouped", lang),
                    t("settings.detail_grouped", lang),
                    "group-sessions-switch",
                    self.preferences.group_sessions,
                    lang,
                )
                yield self._switch_row(
                    "hidden",
                    t("settings.label_hidden", lang),
                    t("settings.detail_hidden", lang),
                    "show-hidden-switch",
                    self.preferences.show_hidden_sessions,
                    lang,
                )
                yield Static(
                    t("settings.section_reading", lang),
                    id="settings-sec-reading",
                    classes="setting-section",
                )
                yield self._switch_row(
                    "follow",
                    t("settings.label_follow", lang),
                    t("settings.detail_follow", lang),
                    "follow-output-switch",
                    self.preferences.follow_output,
                    lang,
                )
                yield self._switch_row(
                    "notifications",
                    t("settings.label_notifications", lang),
                    t("settings.detail_notifications", lang),
                    "notifications-switch",
                    self.preferences.notifications,
                    lang,
                )
            with Horizontal(id="settings-hint"):
                yield Static(self._status_label(lang), id="settings-save-state")
                yield Static(t("settings.close_hint", lang), id="settings-actions")

    @staticmethod
    def _switch_row(
        key: str,
        label: str,
        detail: str,
        switch_id: str,
        value: bool,
        language: str,
    ) -> Horizontal:
        row = Horizontal(classes="setting-row")
        row.compose_add_child(
            Vertical(
                Static(label, id=f"settings-lbl-{key}", classes="setting-label"),
                Static(detail, id=f"settings-det-{key}", classes="setting-detail"),
                classes="setting-copy",
            )
        )
        row.compose_add_child(
            Static(
                t("settings.switch_on" if value else "settings.switch_off", language),
                classes="switch-state",
            )
        )
        row.compose_add_child(Switch(value=value, id=switch_id))
        return row

    def _status_label(self, language: str) -> str:
        if self._last_save_error:
            return t("status.settings_save_failed", language, error=self._last_save_error)
        has_file = getattr(self.app, "preferences_file", None) is not None if self.is_mounted else True
        return t("settings.live_saved" if has_file else "settings.live_memory", language)

    def on_mount(self) -> None:
        self._sync_screen_classes(self.app.size.width, self.app.size.height)
        self.query_one("#language-select", Select).focus()

    def on_resize(self, event: events.Resize) -> None:
        self._sync_screen_classes(event.size.width, event.size.height)

    def _sync_screen_classes(self, width: int, height: int) -> None:
        self.set_class(width < 64, "narrow")
        self.set_class(height < 24, "short")
        default_screen = getattr(self.app, "default_screen", None)
        self.set_class(
            bool(default_screen is not None and default_screen.has_class("monochrome")),
            "monochrome",
        )

    def action_close(self) -> None:
        self.dismiss(self._selected_preferences())

    def on_switch_changed(self, event: Switch.Changed) -> None:
        if self._suppress_events:
            return
        lang = normalize_language(str(self.query_one("#language-select", Select).value))
        if isinstance(event.switch.parent, Horizontal):
            event.switch.parent.query_one(".switch-state", Static).update(
                t("settings.switch_on" if event.value else "settings.switch_off", lang)
            )
        self._apply_live()

    def on_select_changed(self, event: Select.Changed) -> None:
        if self._suppress_events:
            return
        if event.select.id in {"theme-select", "language-select"}:
            self._apply_live()
            if event.select.id == "language-select":
                self._refresh_labels(normalize_language(str(event.value)))

    def _refresh_labels(self, language: str) -> None:
        self._suppress_events = True
        try:
            self.query_one("#settings-title", Label).update(t("settings.title", language))
            self.query_one("#settings-subtitle", Static).update(t("settings.subtitle", language))
            self.query_one("#settings-actions", Static).update(t("settings.close_hint", language))
            for key in ("language", "startup", "view", "reading"):
                self.query_one(f"#settings-sec-{key}", Static).update(
                    t(f"settings.section_{key}", language)
                )
            for key in ("language", "theme", "startup", "grouped", "hidden", "follow", "notifications"):
                self.query_one(f"#settings-lbl-{key}", Static).update(
                    t(f"settings.label_{key}", language)
                )
                self.query_one(f"#settings-det-{key}", Static).update(
                    t(f"settings.detail_{key}", language)
                )
            for switch in self.query(Switch):
                if isinstance(switch.parent, Horizontal):
                    switch.parent.query_one(".switch-state", Static).update(
                        t("settings.switch_on" if switch.value else "settings.switch_off", language)
                    )
            theme_select = self.query_one("#theme-select", Select)
            current_theme = str(theme_select.value)
            theme_select.set_options(self._theme_options(language))
            theme_select.value = current_theme
            self.query_one("#settings-save-state", Static).update(self._status_label(language))
        finally:
            self._suppress_events = False

    def _apply_live(self) -> None:
        prefs = self._selected_preferences()
        self.preferences = prefs
        error = ""
        if self._on_change is not None:
            error = self._on_change(prefs) or ""
        elif hasattr(self.app, "_apply_live_preferences"):
            error = self.app._apply_live_preferences(prefs) or ""
        self._last_save_error = error
        self.query_one("#settings-save-state", Static).update(
            self._status_label(normalize_language(prefs.language))
        )

    def _selected_preferences(self) -> CodexDeckPreferences:
        return CodexDeckPreferences(
            startup_animation=self.query_one("#startup-animation-switch", Switch).value,
            group_sessions=self.query_one("#group-sessions-switch", Switch).value,
            show_hidden_sessions=self.query_one("#show-hidden-switch", Switch).value,
            follow_output=self.query_one("#follow-output-switch", Switch).value,
            notifications=self.query_one("#notifications-switch", Switch).value,
            theme=str(self.query_one("#theme-select", Select).value),
            language=normalize_language(str(self.query_one("#language-select", Select).value)),
        )
