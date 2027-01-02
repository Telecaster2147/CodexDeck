"""Selected session identity, activity, source terminal location, and command output."""

from __future__ import annotations

import time
from collections.abc import Mapping
from typing import ClassVar, Literal, cast

from rich.console import Console
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Vertical
from textual.widgets import ContentSwitcher, RichLog, Static, Tab, Tabs

from codexdeck.models import InstanceSnapshot, SessionHealth, SilenceState
from codexdeck.presentation.source_location import compact_terminal_location
from codexdeck.presentation.tui.activity import (
    _timeline_line,
    _timeline_signature,
    timeline_entries,
)
from codexdeck.presentation.tui.i18n import normalize_language, t
from codexdeck.presentation.tui.navigation import session_marker, session_status, session_title
from codexdeck.presentation.tui.persistent_budget import budget_label
from codexdeck.presentation.tui.terminal_panel import TerminalPanel, active_background_terminals
from codexdeck.presentation.tui.theme import STATE_COLORS, state_colors
from codexdeck.utils import format_duration


def user_notice(session: SessionHealth, *, language: str = "zh") -> str:
    """Show impact and next action, not the observer's internal evidence ledger."""

    if session.attention_request:
        return t("inspector.notice_attention", language)
    if session.current_failure:
        return t("inspector.notice_failure", language)
    if session.network.state.value == "STALLED" or session.silence.state == SilenceState.STALL_SUSPECT:
        return t("inspector.notice_stall", language)
    if session.observation.collector_stale or session.silence.state == SilenceState.OBSERVER_BLIND:
        return t("inspector.notice_stale", language)
    return ""


class DetailTabs(Tabs):
    """Route vertical movement to visible content instead of the session list."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("enter", "app.enter_detail", show=False),
        Binding("down", "app.cursor_down", show=False),
        Binding("up", "app.cursor_up", show=False),
    ]


class SessionInspector(Vertical):
    """Task progress and command output with concise actionable notices."""

    _session_title_value: Text | None = None
    _health_strip_value: Text | None = None
    _mode_strip_value: Text | None = None
    _location_strip_value: Text | None = None
    _terminal_count_value: int = -1
    _terminal_count_lang: str = ""
    _empty_onboarding_options: tuple[object, ...] = ()

    def _language(self) -> str:
        try:
            return normalize_language(getattr(self.app, "language", "zh"))
        except RuntimeError:
            return "zh"

    def compose(self) -> ComposeResult:
        lang = self._language()
        with Vertical(id="inspector-header"):
            yield Static(t("inspector.select_session", lang), id="session-title")
            yield Static(t("inspector.waiting_session", lang), id="health-strip")
            yield Static("", id="session-mode")
            yield Static("", id="source-location")
        yield Static("", id="session-notice")
        yield DetailTabs(
            Tab(t("inspector.tab_activity", lang), id="activity-tab"),
            Tab(t("inspector.tab_terminal", lang), id="terminal-tab"),
            id="detail-tabs",
        )
        with ContentSwitcher(initial="activity-panel", id="detail-content"):
            yield RichLog(
                id="activity-panel",
                min_width=1,
                wrap=True,
                markup=False,
                auto_scroll=True,
                max_lines=1000,
            )
            yield TerminalPanel(id="terminal-panel")

    def apply_language(self, language: str) -> None:
        if not self.is_mounted:
            return
        self.query_one("#activity-tab", Tab).label = t("inspector.tab_activity", language)
        self._terminal_count_lang = ""
        self._session_title_value = None
        self._health_strip_value = None
        self._mode_strip_value = None
        self._location_strip_value = None
        self.query_one(TerminalPanel).apply_language(language)

    def _update_terminal_tab_badge(self, session: SessionHealth | None, language: str) -> None:
        running_count = len(active_background_terminals(session))
        if running_count == self._terminal_count_value and language == self._terminal_count_lang:
            return
        self._terminal_count_value = running_count
        self._terminal_count_lang = language
        label = (
            t("inspector.tab_terminal_count", language, count=running_count)
            if running_count > 0
            else t("inspector.tab_terminal", language)
        )
        self.query_one("#terminal-tab", Tab).label = label

    def show_session(
        self,
        session: SessionHealth | None,
        instance: InstanceSnapshot | None,
        *,
        follow: bool,
    ) -> None:
        language = self._language()
        self._update_terminal_tab_badge(session, language)
        if session is None:
            self.query_one("#session-title", Static).tooltip = None
            self.query_one("#health-strip", Static).tooltip = None
            mode_widget = self.query_one("#session-mode", Static)
            mode_widget.display = False
            mode_widget.tooltip = None
            location_widget = self.query_one("#source-location", Static)
            location_widget.tooltip = None
            location_widget.display = False
            self._session_title_value = None
            self._health_strip_value = None
            self._mode_strip_value = None
            self._location_strip_value = None
            self.query_one("#session-title", Static).update(t("inspector.select_session", language))
            self.query_one("#health-strip", Static).update(t("inspector.waiting_session", language))
            self.query_one("#activity-tab", Tab).label = t("inspector.tab_activity", language)
            log = self.query_one("#activity-panel", RichLog)
            self._timeline_session_key = ""
            self._timeline_signatures: tuple[tuple[object, ...], ...] = ()
            self._timeline_render_options: tuple[object, ...] = ()
            self._render_empty_onboarding(log, language)
            self.query_one("#session-notice", Static).display = False
            self.query_one(TerminalPanel).show_session(None, follow=follow)
            return

        if getattr(self, "_empty_onboarding_options", ()):
            self._empty_onboarding_options = ()
            self.query_one("#activity-panel", RichLog).clear()
        self.query_one("#activity-tab", Tab).label = t("inspector.tab_activity", language)
        self.refresh_session_header(session)

        self._render_timeline(session, instance, follow)
        notice = self.query_one("#session-notice", Static)
        message = user_notice(session, language=language)
        notice.update(message)
        notice.display = bool(message)
        self.query_one(TerminalPanel).show_session(session, follow=follow)

    def refresh_session_header(self, session: SessionHealth) -> None:
        """Refresh selected session title, live status, and source terminal clues."""

        language = self._language()
        colors = state_colors(self.app.current_theme.dark, self.app.current_theme.name)
        marker, color = session_marker(session, colors)
        title = Text(overflow="ellipsis", no_wrap=True)
        title.append(f"{marker}  ", style=f"bold {color}")
        full_title = session_title(session, max_cells=512)
        title.append(full_title, style="bold")
        if title != self._session_title_value:
            self._session_title_value = title
            title_widget = self.query_one("#session-title", Static)
            title_widget.update(title)
            title_widget.tooltip = Text(full_title)

        health = Text(
            f"{session_status(session, language)}  ",
            style="bold",
            overflow="ellipsis",
            no_wrap=True,
        )
        model_name = session.process.model or t("inspector.model_unknown", language)
        if session.phase_since is not None:
            duration_str = format_duration(max(0, time.time() - session.phase_since))
            health.append(f"·  {duration_str}  ·  {model_name}", style=colors["muted"])
        else:
            health.append(f"·  {model_name}", style=colors["muted"])
        self._refresh_session_mode(session, language)
        if health != self._health_strip_value:
            self._health_strip_value = health
            health_widget = self.query_one("#health-strip", Static)
            health_widget.update(health)
            health_widget.tooltip = Text(health.plain)

        needs_highlight = bool(
            session.attention_request
            or session.current_failure
            or session.network.state.value == "STALLED"
            or session.silence.state == SilenceState.STALL_SUSPECT
        )
        is_error = bool(
            session.current_failure
            or session.network.state.value == "STALLED"
            or session.silence.state == SilenceState.STALL_SUSPECT
        )
        compact_loc, sufficient = compact_terminal_location(
            session.process,
            language=language,
            max_cells=120,
        )
        location_widget = self.query_one("#source-location", Static)
        location_widget.display = bool(compact_loc)
        loc_text = Text(overflow="ellipsis", no_wrap=True)
        loc_style = (
            f"bold {colors['error'] if is_error else colors['warning']}"
            if needs_highlight
            else colors["muted"]
        )
        if needs_highlight:
            loc_text.append(f"{compact_loc}  ", style=loc_style)
            loc_text.append(
                f"({t('inspector.location_copy_hint', language)})",
                style=colors["muted"],
            )
        else:
            loc_text.append(compact_loc, style=loc_style)
        location_widget.set_class(needs_highlight, "highlighted")
        if loc_text != self._location_strip_value:
            self._location_strip_value = loc_text
            location_widget.update(loc_text)
            location_widget.tooltip = Text(compact_loc)

    def _refresh_session_mode(self, session: SessionHealth, language: str) -> None:
        colors = state_colors(self.app.current_theme.dark, self.app.current_theme.name)
        segments: list[tuple[str, str]] = []
        if session.continuation_trigger in ("goal", "daemon_recovery"):
            key = (
                "inspector.goal_continuation" if session.continuation_trigger == "goal"
                else "inspector.daemon_recovery"
            )
            segments.append((t(key, language), f"bold {colors['info']}"))
        if session.process.reasoning_effort.lower() == "persistent":
            identity = session.process.instance_identity
            budget = budget_label(identity.codex_home, session.process.model, language) if identity else ""
            raw_persistent = budget or t("inspector.persistent", language)
            mode_part, sep, budget_part = raw_persistent.partition(" · ")
            segments.append((mode_part, f"bold {colors['info']}"))
            if sep and budget_part:
                segments.append((budget_part, colors["muted"]))
        elif session.process.reasoning_effort and not segments:
            segments.append((t("inspector.ordinary", language), colors["muted"]))
        recovery_label = getattr(self.app, "recovery_label", None)
        if callable(recovery_label):
            receipt = recovery_label(session.session_id, language)
            if receipt:
                folded = receipt.casefold()
                is_warning = any(
                    token in folded
                    for token in (
                        "未确认", "等待", "降级",
                        "unverified", "manual", "awaiting", "fallback", "unconfirmed",
                    )
                )
                receipt_style = colors["warning"] if is_warning else colors["success"]
                segments.append((receipt, receipt_style))
        text = Text(overflow="fold")
        for index, (part, style) in enumerate(segments):
            if index:
                text.append(" · ", style=colors["muted"])
            text.append(part, style=style)
        if text == self._mode_strip_value:
            return
        self._mode_strip_value = text
        mode_widget = self.query_one("#session-mode", Static)
        mode_widget.update(text)
        mode_widget.display = bool(segments)
        mode_widget.tooltip = text if segments else None

    def _render_empty_onboarding(self, log: RichLog, language: str) -> None:
        dark = self.app.current_theme.dark
        theme_name = self.app.current_theme.name
        options: tuple[object, ...] = (language, dark, theme_name)
        if getattr(self, "_empty_onboarding_options", ()) == options:
            return
        self._empty_onboarding_options = options
        colors = state_colors(dark, theme_name)
        log.auto_scroll = False
        log.clear()
        for step in range(1, 5):
            log.write(
                Text(t(f"inspector.empty_step_{step}", language), style=colors["muted"]),
                scroll_end=False,
            )
        log.scroll_home(animate=False, immediate=True, x_axis=True, y_axis=True)

    def _render_timeline(
        self,
        session: SessionHealth,
        instance: InstanceSnapshot | None,
        follow: bool,
    ) -> None:
        log = self.query_one("#activity-panel", RichLog)
        render_width = log.size.width
        if not log.display:
            self._timeline_render_options = ("hidden",)
            return
        if render_width < 24:
            return
        language = self._language()
        entries = timeline_entries(
            session,
            instance.auto_compact_token_limit if instance else None,
            auto_compact_token_limit_scope=instance.auto_compact_token_limit_scope if instance else "",
            language=language,
        )
        row_console = Console(
            width=render_width,
            color_system=cast(
                Literal["standard", "256", "truecolor", "windows"] | None,
                self.app.console.color_system,
            ),
        )
        signatures = tuple(_timeline_signature(event) for event in entries)
        dark = self.app.current_theme.dark
        theme_name = self.app.current_theme.name
        colors = state_colors(dark, theme_name)
        render_options: tuple[object, ...] = (render_width, dark, theme_name, language)
        previous_session = getattr(self, "_timeline_session_key", "")
        previous_signatures = getattr(self, "_timeline_signatures", ())
        previous_options = getattr(self, "_timeline_render_options", ())
        same_session = previous_session == session.key
        same_options = previous_options == render_options
        was_at_end = log.is_vertical_scroll_end
        previous_scroll_y = getattr(self, "_resize_scroll_y", log.scroll_y)
        resize_follow = getattr(self, "_resize_follow", None)
        should_follow = (
            resize_follow
            if resize_follow is not None
            else follow and (not same_session or was_at_end)
        )
        self._resize_follow: bool | None = None
        self._resize_scroll_y = log.scroll_y

        self._timeline_session_key = session.key
        self._timeline_signatures = signatures
        self._timeline_render_options = render_options
        log.auto_scroll = follow

        if same_session and same_options and signatures == previous_signatures:
            return

        if (
            same_session
            and same_options
            and previous_signatures
            and signatures[: len(previous_signatures)] == previous_signatures
        ):
            appended = entries[len(previous_signatures) :]
            for index, event in enumerate(appended):
                log.write(
                    self._render_timeline_line(event, render_width, row_console, colors, language),
                    width=render_width,
                    expand=True,
                    shrink=True,
                    scroll_end=should_follow and index == len(appended) - 1,
                )
            if should_follow:
                log.scroll_end(animate=False, immediate=True, x_axis=False)
                log.scroll_to(x=0, animate=False, immediate=True)
            return

        log.auto_scroll = False
        log.clear()
        if not entries:
            log.write(Text(t("inspector.no_events", language), style=colors["muted"]), scroll_end=False)
            log.scroll_home(animate=False, immediate=True, x_axis=True, y_axis=True)
            log.auto_scroll = follow
            return
        for index, event in enumerate(entries):
            log.write(
                self._render_timeline_line(event, render_width, row_console, colors, language),
                width=render_width,
                expand=True,
                shrink=True,
                scroll_end=should_follow and index == len(entries) - 1,
            )
        if should_follow:
            log.scroll_end(animate=False, immediate=True, x_axis=False)
            log.scroll_to(x=0, animate=False, immediate=True)
        elif same_session:
            log.scroll_to(
                x=0,
                y=previous_scroll_y,
                animate=False,
                immediate=True,
                force=True,
            )
        else:
            log.scroll_home(animate=False, immediate=True, x_axis=True, y_axis=True)
        log.auto_scroll = follow

    @staticmethod
    def _render_timeline_line(
        event: object,
        width: int,
        console: Console,
        colors: Mapping[str, str] = STATE_COLORS,
        language: str = "zh",
    ) -> Text:
        lines = console.render_lines(
            _timeline_line(event, colors, language=language),
            console.options.update_width(width),
            pad=False,
        )
        rendered = Text()
        for line_index, line in enumerate(lines):
            for segment in line:
                if not segment.control:
                    rendered.append(segment.text, style=segment.style)
            if line_index < len(lines) - 1:
                rendered.append("\n")
        return rendered

    def reflow_activity(
        self,
        session: SessionHealth,
        instance: InstanceSnapshot | None,
        *,
        follow: bool,
        was_at_end: bool,
        scroll_y: float,
    ) -> None:
        """Re-render stored RichLog strips after the available width changes."""
        self._timeline_render_options = ("force-reflow",)
        self._resize_follow = follow and was_at_end
        self._resize_scroll_y = scroll_y
        self.show_session(
            session,
            instance,
            follow=follow,
        )
