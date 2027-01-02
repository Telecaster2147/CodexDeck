"""Optional shell around the existing monitor. No session is started by navigation."""

from __future__ import annotations

import inspect
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path

from codexdeck.codex.paths import ProcReader
from codexdeck.config import VERSION
from codexdeck.models import MonitorSnapshot
from codexdeck.preferences import load_preferences, preferences_path
from codexdeck.presentation.tui import textual_app
from codexdeck.presentation.tui.controls import (
    ControlsScreen,
    ShortcutFooter,
    build_f1_palette_commands,
    build_global_palette_commands,
)
from codexdeck.presentation.tui.textual_app import CodexDeckApp
from codexdeck.presentation.tui.theme import ensure_wt_truecolor, state_colors
from codexdeck.utils import operator_text
from rich.cells import cell_len
from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.css.query import NoMatches
from textual.widgets import Button, Input, Static

from . import panel_data
from .i18n import (
    BRAILLE_SPINNER,
    HELP_SECTIONS,
    MAINT,
    SHELL,
    mode_label,
    normalize_lang,
    page_labels,
    page_titles,
)
from .library import LibraryPage
from .maintenance import MaintenancePage
from .page_help import page_guide_sections
from .panel import QuotaPage, compact_summary
from .panel_common import Choice, ChoiceDialog
from .tasks import running

HERE = Path(__file__).parent
PAGES = {2: QuotaPage, 3: LibraryPage, 4: MaintenancePage}
LABELS = page_labels("zh")
_ZH_COMPACT_LABELS = ("运行", "轮换", "会话", "维护")
_EN_COMPACT_LABELS = ("Mon", "Homes", "Lib", "Maint")
# Textual 8.2 interprets the traditional ESC + digit sequences as macOS
# Option characters. Keep those printable in editors and modal dialogs.
_LEGACY_ALT_PAGES = {
    "inverted_exclamation_mark": 1, "trade_mark_sign": 2, "pound_sign": 3, "cent_sign": 4,
}


def _managed(process) -> str:
    """Only trust an explicit marker on this same incarnation of the process."""
    try:
        reader = ProcReader()
        if not process.identity.start_time or reader.identity(process.pid) != process.identity:
            return ""
        raw = (Path("/proc") / str(process.pid) / "environ").read_bytes()
        fields = raw.split(b"\0")
        if b"CODEXDECK_MANAGED=1" not in fields or reader.identity(process.pid) != process.identity:
            return ""
        for field in fields:
            if re.fullmatch(rb"CODEXDECK_ROTATION_GROUP=[A-Za-z0-9][A-Za-z0-9_-]{0,47}", field):
                return "Auto · " + field.partition(b"=")[2].decode("ascii")
        return "Auto"
    except (OSError, ValueError):
        return ""


def _extract_quota_badge(summary: str, lang: str) -> str:
    group, *fields = summary.split(" · ")
    short = next((field for field in fields if field.startswith("5h ")), "")
    week_label = "Week" if lang == "en" else "周"
    week = next((field for field in fields if field.startswith(f"{week_label} ")), "")
    quota = short or week
    if week and (short.endswith((" N/A", " 不适用")) or (
        week.endswith("%") and not short.endswith("%")
    )):
        quota = week
    if quota:
        return f"{group[:12]} · {quota}"
    return SHELL[lang]["quota_na"]


def _render_metrics_capsule(
    lang: str,
    width: int,
    session_count: int,
    pending: int,
    issues: int,
    quota_badge: str,
    colors: Mapping[str, str],
) -> Text:
    muted = colors["muted"]
    pending_style = f"bold {colors['warning']}" if pending > 0 else muted
    issues_style = f"bold {colors['error']}" if issues > 0 else muted
    text = Text(no_wrap=True, overflow="ellipsis")
    if width >= 100:
        if lang == "en":
            text.append(f"Sessions {session_count}  ", style=muted)
            text.append(f"Pending {pending}", style=pending_style)
            text.append("  ", style=muted)
            text.append(f"Issues {issues}", style=issues_style)
        else:
            text.append(f"会话 {session_count}  ", style=muted)
            text.append(f"待处理 {pending}", style=pending_style)
            text.append("  ", style=muted)
            text.append(f"异常 {issues}", style=issues_style)
        if quota_badge:
            text.append(f" · {quota_badge}", style=muted)
    elif width >= 74:
        if quota_badge:
            short_quota = quota_badge.rsplit(" · ", 1)[-1]
            text.append(f"{short_quota} · ", style=muted)
        if lang == "en":
            text.append(f"Sess {session_count} · ", style=muted)
            text.append(f"Pend {pending}", style=pending_style)
            if not quota_badge:
                text.append(" · ", style=muted)
                text.append(f"Err {issues}", style=issues_style)
        else:
            text.append(f"会话 {session_count} · ", style=muted)
            text.append(f"待 {pending}", style=pending_style)
            if not quota_badge:
                text.append(" · ", style=muted)
                text.append(f"异常 {issues}", style=issues_style)
    else:
        if lang == "en":
            text.append(f"S{session_count} ", style=muted)
            text.append(f"P{pending}", style=pending_style)
            text.append(" ", style=muted)
            text.append(f"!{issues}", style=issues_style)
        else:
            text.append(f"会{session_count} ", style=muted)
            text.append(f"待{pending}", style=pending_style)
            text.append(" ", style=muted)
            text.append(f"异{issues}", style=issues_style)
    return text


def _should_show_quota_badge() -> bool:
    view = panel_data.read_quota(directory=panel_data.AUTO_DIR)
    if view.issue:
        return True
    return (
        len(view.rows) > 1 or view.group is not None
        or view.short.remaining is not None or view.week.remaining is not None
    )


class Dashboard(CodexDeckApp):
    @staticmethod
    def recovery_label(thread_id, language):
        from codex_auto.recovery_receipts import recovery_label

        return recovery_label(thread_id, language)

    CSS_PATH = [
        Path(textual_app.__file__).with_name("codexdeck.tcss"),
        *sorted(HERE.glob("*.tcss")),
    ]
    BINDINGS = [
        *(Binding(f"f{i}", f"page({i})", label) for i, label in enumerate(LABELS, 1)),
        *(Binding(f"alt+{i}", f"page({i})", f"F{i}", show=False) for i in range(1, 5)),
        Binding("left_square_bracket", "prev_page", "上一页", show=False),
        Binding("right_square_bracket", "next_page", "下一页", show=False),
        Binding("ctrl+g", "cycle_page", "切页"),
        Binding("ctrl+k", "cancel_task", "停止任务", priority=True),
    ]

    def __init__(self, *args, **kwargs):
        self.page = 1
        self.pages = {}
        self.last_focus = {}
        self.deck_task = None
        self._quit_when_ready = False
        self._contexts = {}
        self._summary = ""
        self._summary_at = 0.0
        self._show_quota = True
        self._indicators = {}
        self._spinner_frame = 0
        super().__init__(*args, **kwargs)

    def _current_language(self) -> str:
        return normalize_lang(getattr(self, "language", "zh"))

    def compose(self) -> ComposeResult:
        lang = self._current_language()
        labels = page_labels(lang)
        with Horizontal(id="deck-nav"):
            yield Static(SHELL[lang]["brand"], id="deck-brand", markup=False)
            for number, name in enumerate(labels, 1):
                yield Button(f"F{number} {name}", id=f"deck-f{number}", classes="deck-switch")
            yield Static("", id="deck-count", markup=False)
        yield Static("", id="deck-summary", markup=False)
        yield from super().compose()
        yield Vertical(id="deck-zone")

    async def on_mount(self):
        await super().on_mount()
        self.default_screen.add_class("managed")
        self.query_one("#deck-f1").add_class("chosen")
        self._sync_nav_labels()
        self._read_contexts()
        self.set_interval(0.15, self._show_progress)
        self.call_after_refresh(self._show_progress)

    async def _rebuild_navigation(self) -> None:
        if self.page == 1:
            await super()._rebuild_navigation()

    async def _clock_tick(self) -> None:
        if self.page == 1:
            await super()._clock_tick()

    def on_resize(self, event: events.Resize) -> None:
        super().on_resize(event)
        if self._is_mounted and not self._monitor_closing:
            self._sync_nav_labels()
            self._show_progress()

    def _sync_nav_labels(self) -> None:
        if not self._is_mounted or self._monitor_closing:
            return
        lang = self._current_language()
        width = self.size.width
        hide_brand = width < (96 if lang == "en" else 88)
        self.default_screen.set_class(hide_brand, "deck-hide-brand")
        self.default_screen.set_class(width < 72, "deck-compact-nav")
        if lang == "en" and width < 104:
            labels = _EN_COMPACT_LABELS
        elif lang == "zh" and width < 72:
            labels = _ZH_COMPACT_LABELS
        else:
            labels = page_labels(lang)
        for idx, name in enumerate(labels, 1):
            label = f"F{idx} {name}"
            try:
                button = self.query_one(f"#deck-f{idx}", Button)
            except NoMatches:
                continue
            if str(button.label) != label:
                button.label = label

    def _on_language_changed(self) -> None:
        base_hook = getattr(super(), "_on_language_changed", None)
        if callable(base_hook):
            base_hook()
        lang = self._current_language()
        self._sync_nav_labels()
        for page in self.pages.values():
            if hasattr(page, "apply_language"):
                page.apply_language(lang)
        self._summary_at = 0.0
        self._show_progress()
        self._update_shortcut_footer()

    @property
    def deck_active_homes(self) -> set[Path]:
        return {
            instance.paths.codex_home
            for instance in self.snapshot.instances
            if any(not s.process_exited for s in instance.sessions)
        }

    def navigation_row_context(self, session) -> str:
        return self._contexts.get(session.key, "")

    def _read_contexts(self):
        fresh = {}
        for instance in self.snapshot.instances:
            name = instance.paths.codex_home.name
            for item in instance.sessions:
                p = item.process
                if not item.process_exited:
                    if p.identity not in self._indicators:
                        self._indicators[p.identity] = _managed(p)
                    fresh[p.identity] = self._indicators[p.identity]
                self._contexts[item.key] = (
                    f"{name} · {fresh[p.identity]}" if fresh.get(p.identity) else name
                )
        self._indicators = fresh

    def show_task_busy(self) -> None:
        # A floating toast can split double-width characters at underlying
        # widget boundaries. Keep this warning on the full-width task line.
        tasks = running(self)
        if tasks:
            tasks[0].notice_until = time.monotonic() + 3
            self._show_progress()

    def _page_task(self, tasks):
        widget = self.pages.get(self.page)
        return next((task for task in tasks if getattr(task, "widget", widget) is widget), None)

    def _can_cancel(self, task):
        return task is not None and task.cancellable and not self._stopping(task)

    @staticmethod
    def _stopping(task):
        stop = getattr(task, "stop", None)
        return stop is not None and stop.is_set()

    def _show_progress(self):
        if not self.is_mounted or self._monitor_closing:
            return
        lang = self._current_language()
        strings = SHELL[lang]
        now = time.monotonic()
        if now >= self._summary_at:
            self._summary_at = now + 2
            self._contexts.clear()
            self._read_contexts()
            try:
                self._summary = compact_summary(self.size.width, lang)
                self._show_quota = _should_show_quota_badge()
            except (ValueError, OSError, KeyError, TypeError):
                self._summary = strings["summary_fallback"]
                self._show_quota = True
        tasks = running(self)
        if not tasks and self._quit_when_ready:
            super().action_request_quit()
            return

        detail = []
        busy_notice = any(now < getattr(task, "notice_until", 0) for task in tasks)
        capsule: str | Text
        if tasks:
            spinner = BRAILLE_SPINNER[self._spinner_frame % len(BRAILLE_SPINNER)]
            self._spinner_frame = (self._spinner_frame + 1) % len(BRAILLE_SPINNER)
            active = self._page_task(tasks)
            full_detail = len(tasks) > 1
            capsule = f"{spinner} {strings['running_count'].format(count=len(tasks))}"
            page_numbers = {widget: number for number, widget in self.pages.items()}
            for task in tasks:
                elapsed = max(0.0, now - task.started)
                cancel = strings["cancel_hint"] if task is active and self._can_cancel(task) else ""
                title = f"{task.title} {elapsed:.0f}s"
                message = strings["cancel_progress"] if self._stopping(task) else task.message
                if full_detail:
                    number = page_numbers.get(getattr(task, "widget", None))
                    heading = f"F{number} {title}" if number else title
                    detail.append(" · ".join(filter(None, (heading, cancel, message))))
                else:
                    capsule = " · ".join(filter(None, (f"{spinner} {title}", cancel)))
                    if message:
                        detail.append(message)
        else:
            session_count, _, pending, issues = self._session_counts(include_hidden=self.show_hidden)
            quota_badge = _extract_quota_badge(self._summary, lang) if self._show_quota else ""
            colors = state_colors(self.current_theme.dark, self.current_theme.name)
            capsule = _render_metrics_capsule(
                lang, self.size.width, session_count, pending, issues, quota_badge, colors,
            )

        try:
            count_node = self.query_one("#deck-count", Static)
            summary_node = self.query_one("#deck-summary", Static)
        except NoMatches:
            return
        if busy_notice:
            if len(detail) == 1:
                detail[0] = f"{strings['busy_notice']} · {detail[0]}"
            else:
                detail.insert(0, strings["busy_notice"])
        self.default_screen.set_class(bool(detail), "deck-task-detail")
        summary_node.set_class(busy_notice, "task-busy")
        count_node.set_class(bool(tasks), "task-running")
        avail_count = count_node.content_size.width
        if avail_count <= 0 and count_node.size.width <= 0:
            avail_count = max(0, self.size.width // 2)
        fitted_capsule: str | Text
        if avail_count <= 0:
            fitted_capsule = ""
        elif isinstance(capsule, Text):
            fitted_capsule = capsule.copy()
            if cell_len(fitted_capsule.plain) > avail_count:
                fitted_capsule.truncate(avail_count, overflow="ellipsis")
        else:
            fitted_capsule = operator_text(capsule, max_cells=avail_count)
        if count_node.content != fitted_capsule:
            count_node.update(fitted_capsule)
        fitted_detail = "\n".join(
            operator_text(line, max_cells=max(8, self.size.width - 2)) for line in detail
        )
        if summary_node.content != fitted_detail:
            summary_node.update(fitted_detail)

    def _update_status_line(self) -> None:
        if self.page == 1:
            super()._update_status_line()

    def _restore_focus_after_small(self) -> None:
        if self.page != 1:
            self.call_after_refresh(self._focus_page, self.page)
        else:
            super()._restore_focus_after_small()

    def _update_shortcut_footer(self, *, width: int | None = None) -> None:
        if (
            not self._is_mounted
            or self._monitor_closing
            or not self.screen_stack
            or self.screen is not self.default_screen
        ):
            return
        if self.page == 1:
            super()._update_shortcut_footer(width=width)
            return
        lang = self._current_language()
        page = self.pages.get(self.page)
        hints = (
            page.footer_hints(lang)
            if page is not None and hasattr(page, "footer_hints")
            else SHELL[lang]["default_page_hints"]
        )
        typing = isinstance(self.focused, Input)
        if typing:
            hints = (("Tab", "切换焦点" if lang == "zh" else "Move focus", "tab"),)
        resolved_width = self.size.width if width is None else width
        try:
            footer = self.query_one(ShortcutFooter)
            if hasattr(footer, "show_custom_context"):
                footer.show_custom_context(
                    mode_label(self.page, lang),
                    hints,
                    width=resolved_width,
                    status_text="",
                    quit_label="退出" if lang == "zh" else "Quit",
                    quit_key="Ctrl+Q" if typing else "q",
                )
            else:
                footer.show_context("navigation", width=resolved_width, back_available=True)
        except NoMatches:
            return

    def deck_palette_commands(self) -> list[tuple[str, str, Callable[[], object]]]:
        lang = self._current_language()
        strings = SHELL[lang]

        def wrap_page_command(target_page: int, callback: Callable[[], object]) -> Callable[[], object]:
            async def invoke() -> None:
                if self.page != target_page:
                    await self.action_page(target_page)
                    if self.page == target_page:
                        self.call_after_refresh(lambda: self.call_later(invoke_if_current))
                    return
                result = callback()
                if inspect.isawaitable(result):
                    await result

            def invoke_if_current():
                if self.page == target_page and self.screen is self.default_screen:
                    return callback()

            return invoke

        commands: list[tuple[str, str, Callable[[], object]]] = [
            (title, help_text, wrap_page_command(1, cb))
            for title, help_text, cb in build_f1_palette_commands(self)
        ]
        commands.extend(build_global_palette_commands(self))

        titles = page_titles(lang)
        for idx, title in enumerate(titles, 1):
            commands.append((
                strings["palette_switch_title"].format(title=title),
                strings["palette_switch_help"].format(title=title),
                lambda num=idx: self.action_page(num),
            ))
        commands.extend([
            (*strings["palette_next"], self.action_next_page),
            (*strings["palette_prev"], self.action_prev_page),
            (*strings["palette_cycle"], self.action_cycle_page),
        ])
        if self._can_cancel(self._page_task(running(self))):
            commands.append((*strings["palette_cancel"], self.action_cancel_task))

        # Navigation must work before lazy mounting, without loading any Home
        # data just because the palette opened. Row actions require a real page.
        def page_method(number: int, method: str) -> Callable[[], object]:
            def invoke():
                return getattr(self.pages[number], method)()

            return wrap_page_command(number, invoke)

        commands.append((*strings["browse_groups"], page_method(2, "action_browse_groups")))
        commands.append((*strings["open_storage"], page_method(4, "action_storage")))
        for num in (2, 3):
            page = self.pages.get(num)
            if page is not None:
                for title, help_text, cb in page.palette_commands(lang):
                    commands.append((title, help_text, wrap_page_command(num, cb)))
            elif num == 3:
                commands.append((*strings["filter_workspace"], page_method(3, "action_focus_search")))

        # The Tools commands must always show their actual scope before preview.
        for key, method in (
            ("palette_rescan", "action_rescan"),
            ("palette_combo", "action_preview_combo"),
            ("palette_single", "action_preview_single"),
            ("palette_config_sync", "action_open_config_sync"),
        ):
            def run_tool(op: str = method):
                page = self.pages[4]
                if op != "action_open_config_sync" and page.active_tab != "tools":
                    page.switch_tab("tools")
                return getattr(page, op)()

            commands.append((*MAINT[lang][key], wrap_page_command(4, run_tool)))
        return commands

    def on_button_pressed(self, event: Button.Pressed):
        if event.button.has_class("deck-switch"):
            event.stop()
            self.call_later(self.action_page, int(event.button.id[-1]))

    def check_action(self, action, parameters):
        if not self.screen_stack:
            return False
        if self.screen is not self.default_screen:
            # Textual implements modal Tab traversal on the application.
            return action in {"focus_next", "focus_previous"}
        if action in {"prev_page", "next_page", "settings"} and isinstance(self.focused, Input):
            return False
        if action == "cancel_task" and not self._can_cancel(self._page_task(running(self))):
            return False
        if self.page != 1 and action not in {
            "page",
            "cycle_page",
            "prev_page",
            "next_page",
            "request_quit",
            "cancel_task",
            "back",
            "quit",
            "focus_next",
            "focus_previous",
            "help",
            "settings",
            "command_palette",
        }:
            return False
        return super().check_action(action, parameters)

    async def action_cycle_page(self):
        await self.action_page(self.page % 4 + 1)

    async def action_next_page(self):
        if isinstance(self.focused, Input):
            return
        await self.action_page(self.page % 4 + 1)

    async def action_prev_page(self):
        if isinstance(self.focused, Input):
            return
        await self.action_page((self.page - 2) % 4 + 1)

    def action_cancel_task(self):
        task = self._page_task(running(self))
        if self._can_cancel(task):
            task.stop.set()
            self._show_progress()

    async def action_back(self):
        if self.page == 4:
            page = self.pages.get(4)
            if page is not None and getattr(page, "active_tab", "tools") in {"config", "storage"}:
                page.switch_tab("tools")
                return
        if self.page != 1:
            await self.action_page(1)
        else:
            await super().action_back()

    def action_help(self):
        lang = self._current_language()
        guide = page_guide_sections(self.page, lang)
        if self.page == 1:
            try:
                self.push_screen(
                    ControlsScreen(
                        version=VERSION, language=lang, prepend_sections=(*guide, HELP_SECTIONS[lang][0])
                    )
                )
                return
            except TypeError:
                return super().action_help()
        strings = SHELL[lang]
        try:
            self.push_screen(
                ControlsScreen(
                    version=VERSION,
                    language=lang,
                    title=strings["help_title"],
                    subtitle=strings["help_subtitle"],
                    prepend_sections=guide,
                    sections=HELP_SECTIONS[lang],
                )
            )
        except TypeError:
            body = "\n\n".join(
                section_title + "\n" + "\n".join(f"  {key:<12} {desc}" for key, desc in rows)
                for section_title, rows in (*guide, *HELP_SECTIONS[lang])
            )
            self.push_screen(ChoiceDialog(strings["help_title"], body))

    def on_key(self, event: events.Key) -> None:
        legacy = _LEGACY_ALT_PAGES.get(event.key)
        if legacy and self.screen is self.default_screen and not isinstance(self.focused, Input):
            if self._startup_visible:
                self._dismiss_startup()
            event.stop()
            event.prevent_default()
            self.call_later(self.action_page, legacy)
            return
        if not self._startup_visible:
            return
        first_page = {"ctrl+g": 2, "right_square_bracket": 2, "left_square_bracket": 4}
        if event.key in first_page or re.fullmatch(r"(?:f|alt\+)[1-4]", event.key):
            self._dismiss_startup()
            event.stop()
            event.prevent_default()
            self.call_later(self.action_page, first_page.get(event.key) or int(event.key[-1]))

    async def action_page(self, number: int):
        if number == self.page or self._startup_visible or self.screen is not self.default_screen:
            return
        if self.size.width < 50 or self.size.height < 20:
            return
        focus = self.focused
        if focus and not focus.has_class("deck-switch"):
            self.last_focus[self.page] = focus
        old = self.page
        self.page = number
        self.default_screen.set_class(number != 1, "deck-other")
        for i in range(1, 5):
            self.query_one(f"#deck-f{i}").set_class(i == number, "chosen")
        if old in self.pages:
            self.pages[old].display = False
        if number == 1:
            await self._rebuild_navigation()
            self._schedule_detail_reflow()
        else:
            lang = self._current_language()
            newly_mounted = number not in self.pages
            if newly_mounted:
                page = self.pages[number] = PAGES[number]()
                await self.query_one("#deck-zone").mount(page)
            page = self.pages[number]
            page.display = True
            if number == 2:
                # HomePanel refreshes once after mounting. Existing pages already
                # received any language changes and just need fresh local data.
                if not newly_mounted:
                    page.refresh_page()
            else:
                if hasattr(page, "apply_language"):
                    page.apply_language(lang)
                page.refresh_page()
        self._summary_at = 0
        self._show_progress()
        self._update_shortcut_footer()
        self.call_after_refresh(self._focus_page, number)

    def _focus_page(self, number):
        if self.page != number or self.screen is not self.default_screen:
            return
        focus = self.last_focus.get(number)
        if focus and focus.is_mounted and focus.is_on_screen and not focus.disabled:
            focus.focus()
        elif number == 1:
            self.query_one(
                "#detail-tabs" if self.compact_detail and self.compact else "#session-list"
            ).focus()
        elif number in (2, 3):
            self.query_one("#quota-table" if number == 2 else "#library-table").focus()
        else:
            self.screen.focus_next("#deck-zone *")
        self._update_shortcut_footer()

    def action_request_quit(self):
        if self._quit_when_ready:
            return
        tasks = running(self)
        if not tasks:
            return super().action_request_quit()
        lang = self._current_language()
        strings = SHELL[lang]
        choices = [Choice("wait", strings["quit_wait"])]
        if any(self._can_cancel(task) for task in tasks):
            choices.append(Choice("stop", strings["quit_stop"]))

        def decide(answer):
            if answer is None:
                return
            self._quit_when_ready = True
            if answer == "stop":
                for task in tasks:
                    if self._can_cancel(task):
                        task.stop.set()
            self._show_progress()

        self.push_screen(
            ChoiceDialog(strings["quit_title"], "\n".join(task.title for task in tasks), tuple(choices)),
            decide,
        )

    async def action_quit(self):
        self.action_request_quit()


def run_dashboard(engine, use_color, flat, show_all=False):
    ensure_wt_truecolor(use_color=use_color)
    path = preferences_path()
    preferences = load_preferences(path)
    if show_all:
        preferences = replace(preferences, show_hidden_sessions=True)
    prepare = preferences.startup_animation
    snapshot = (
        MonitorSnapshot("", engine.interval, [])
        if prepare
        else engine.prepare_initial_snapshot()
    )
    app = Dashboard(
        engine,
        snapshot,
        use_color=use_color,
        flat=flat,
        preferences=preferences,
        preferences_file=path,
        prepare_on_start=prepare,
    )
    return app.run() or snapshot
