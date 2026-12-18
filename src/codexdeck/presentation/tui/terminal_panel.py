"""Read-only current background-process terminal panel."""

from __future__ import annotations

import re
import time

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.widgets import DataTable, Input, RichLog, Static

from codexdeck.models import (
    RUNNING_TERMINAL_STATUSES,
    SessionHealth,
    TerminalSessionSummary,
)
from codexdeck.presentation.tui.i18n import normalize_language, t
from codexdeck.presentation.tui.theme import STATE_COLORS, state_colors
from codexdeck.utils import compact_path, format_duration, operator_text


def active_background_terminals(session: SessionHealth | None) -> list[TerminalSessionSummary]:
    """Return active non-stale background terminals for a session."""

    if session is None:
        return []
    return [
        terminal
        for terminal in session.terminal_sessions
        if terminal.status in RUNNING_TERMINAL_STATUSES
        and bool(terminal.process_id)
        and terminal.process_active
        and not terminal.stale
    ]


class TerminalLog(RichLog):
    can_focus = True


class TerminalPanel(Vertical):
    """Read-only view of currently running background processes."""

    def _language(self) -> str:
        try:
            return normalize_language(getattr(self.app, "language", "zh"))
        except RuntimeError:
            return "zh"

    def _theme_colors(self) -> dict[str, str]:
        if not self.is_mounted:
            return dict(STATE_COLORS)
        return dict(state_colors(self.app.current_theme.dark, self.app.current_theme.name))

    def compose(self) -> ComposeResult:
        lang = self._language()
        yield Static(
            f"{t('terminal.empty_header_title', lang)}  ·  {t('terminal.empty', lang)}",
            id="terminal-header",
        )
        yield Input(
            placeholder=t("app.search.terminal", lang),
            id="terminal-search",
            classes="settled",
        )
        yield DataTable(id="terminal-list", cursor_type="row", show_header=False)
        yield TerminalLog(
            id="terminal-output",
            min_width=1,
            wrap=True,
            markup=False,
            auto_scroll=True,
            max_lines=5000,
        )

    def on_mount(self) -> None:
        table = self.query_one("#terminal-list", DataTable)
        table.add_column(t("terminal.column_process", self._language()), key="process")
        self._session_key = ""
        self._terminals: dict[str, TerminalSessionSummary] = {}
        self._row_keys: tuple[str, ...] = ()
        self._selected_terminal_id = ""
        self._output_signatures: tuple[tuple[object, ...], ...] = ()
        self._output_terminal_id = ""
        self._output_session_key = ""
        self._output_render_width = 0
        self._output_render_dark = self.app.current_theme.dark
        self._output_render_theme = self.app.current_theme.name
        self._output_render_language = self._language()
        self._search_query = ""
        self._match_rows: list[int] = []
        self._row_visual_offsets: list[int] = []
        self._match_index = -1

    def apply_language(self, language: str) -> None:
        if not self.is_mounted:
            return
        self.query_one("#terminal-search", Input).placeholder = t("app.search.terminal", language)
        self._output_signatures = ()
        self._render_selected(bool(getattr(self.app, "follow", True)))

    def _command_label(self, terminal: TerminalSessionSummary, language: str) -> str:
        command = terminal.command or t("terminal.bg_process", language)
        return operator_text(command, max_cells=80)

    def _process_label(self, terminal: TerminalSessionSummary, now: float) -> Text:
        language = self._language()
        colors = self._theme_colors()
        label = Text("● ", style=f"bold {colors['success']}")
        label.append(operator_text(terminal.process_id, max_cells=32), style="bold")
        label.append(f"  {self._command_label(terminal, language)}", style=colors["text"])
        if terminal.last_output_at is not None:
            ago = t("terminal.ago", language, duration=format_duration(max(0, now - terminal.last_output_at)))
            label.append(f"  ·  {ago}", style=colors["muted"])
        return label

    def show_session(self, session: SessionHealth | None, *, follow: bool) -> None:
        if not self.is_mounted:
            return
        terminals = active_background_terminals(session)
        self._session_key = session.key if session else ""
        self._terminals = {item.terminal_id: item for item in terminals}
        self.set_class(len(terminals) <= 1, "single-terminal")
        row_keys = tuple(item.terminal_id for item in terminals)
        table = self.query_one("#terminal-list", DataTable)
        if row_keys != self._row_keys:
            previous = self._selected_terminal_id
            table.clear(columns=False)
            now = time.time()
            for terminal in terminals:
                table.add_row(
                    self._process_label(terminal, now),
                    key=terminal.terminal_id,
                )
            self._row_keys = row_keys
            selected = (
                previous
                if previous in row_keys
                else next(
                    (
                        item.terminal_id
                        for item in reversed(terminals)
                        if item.status in RUNNING_TERMINAL_STATUSES
                    ),
                    row_keys[-1] if row_keys else "",
                )
            )
            self._selected_terminal_id = selected
            if selected:
                table.move_cursor(row=row_keys.index(selected))
        else:
            now = time.time()
            for terminal in terminals:
                table.update_cell(
                    terminal.terminal_id,
                    "process",
                    self._process_label(terminal, now),
                )
        if not terminals:
            self._selected_terminal_id = ""
        self._render_selected(follow)

    def _header(self, terminal: TerminalSessionSummary | None) -> Text:
        language = self._language()
        colors = self._theme_colors()
        header = Text(overflow="ellipsis", no_wrap=True)
        if terminal is None:
            header.append(t("terminal.empty_header_title", language), style=f"bold {colors['info']}")
            header.append(f"  ·  {t('terminal.empty', language)}", style=colors["muted"])
            return header
        header.append(t("terminal.running", language), style=f"bold {colors['success']}")
        if terminal.dropped_bytes or terminal.upstream_truncated:
            header.append(f"  ·  {t('terminal.truncated', language)}", style=colors["warning"])
        if self._search_query:
            current = self._match_index + 1 if self._match_rows else 0
            header.append(
                f"  ·  {t('terminal.match_count', language, current=current, total=len(self._match_rows))}",
                style=f"bold {colors['warning'] if self._match_rows else colors['error']}",
            )
        return header

    def _prompt_renderable(self, terminal: TerminalSessionSummary) -> Text:
        language = self._language()
        prompt_path = operator_text(compact_path(terminal.cwd), max_cells=80) if terminal.cwd else "~"
        command = terminal.command
        if not command:
            command = (
                t("terminal.bg_pid", language, pid=terminal.process_id)
                if terminal.process_id
                else t("terminal.bg_process", language)
            )
        colors = self._theme_colors()
        prompt = Text(prompt_path, style=f"bold {colors['info']}")
        prompt.append(" $ ", style=f"bold {colors['success']}")
        prompt.append(operator_text(command, max_cells=160), style=colors["text"])
        if self._search_query:
            prompt.highlight_regex(
                re.escape(self._search_query),
                style="bold reverse",
            )
        return prompt

    def _chunk_renderables(self, chunk: object) -> list[Text]:
        stream = str(getattr(chunk, "stream", "combined"))
        tag = {
            "stdout": "OUT",
            "stderr": "ERR",
            "system": "SYS",
            "combined": "TTY",
        }.get(stream, stream.upper()[:3])
        colors = self._theme_colors()
        color = {"stderr": colors["error"], "system": colors["warning"]}.get(stream, colors["text"])
        value = str(getattr(chunk, "text", ""))
        lines = value.splitlines() or ([""] if value else [])
        rows: list[Text] = []
        for line in lines:
            text = Text(f"{tag:<3} │ ", style=f"bold {color}")
            text.append(operator_text(line, max_cells=240), style=color)
            if self._search_query:
                text.highlight_regex(
                    re.escape(self._search_query),
                    style="bold reverse",
                )
            rows.append(text)
        return rows

    def _terminal_rows(self, terminal: TerminalSessionSummary | None) -> list[Text]:
        if terminal is None:
            return []
        language = self._language()
        colors = self._theme_colors()
        rows = [self._prompt_renderable(terminal)]
        rows.extend(row for chunk in terminal.chunks for row in self._chunk_renderables(chunk))
        if not terminal.chunks:
            rows.append(Text(t("terminal.waiting_output", language), style=colors["muted"]))
        return rows

    def _render_selected(self, follow: bool) -> None:
        language = self._language()
        dark = self.app.current_theme.dark
        theme_name = self.app.current_theme.name
        colors = state_colors(dark, theme_name)
        style_changed = (
            self._output_render_dark != dark
            or self._output_render_theme != theme_name
            or self._output_render_language != language
        )
        terminal = self._terminals.get(self._selected_terminal_id)
        log = self.query_one("#terminal-output", TerminalLog)
        header = self.query_one("#terminal-header", Static)
        if not log.is_on_screen:
            header.update(self._header(terminal))
            return
        render_width = log.size.width
        if render_width < 24:
            return
        self._output_render_dark = dark
        self._output_render_theme = theme_name
        self._output_render_language = language
        if terminal is None:
            self._match_rows = []
            self._match_index = -1
            header.update(self._header(terminal))
            if style_changed or self._output_terminal_id or self._output_signatures or not log.lines:
                log.clear()
                log.write(
                    Text(t("terminal.empty", language), style=colors["muted"]),
                    scroll_end=False,
                )
                log.scroll_home(animate=False, immediate=True, x_axis=True, y_axis=True)
            self._output_terminal_id = ""
            self._output_signatures = ()
            self._output_render_width = 0
            self._row_visual_offsets = []
            return
        signatures = (
            ("prompt", terminal.cwd, terminal.command, terminal.process_id, self._search_query, language),
            *(
                (
                    chunk.source_id,
                    chunk.sequence,
                    chunk.stream,
                    chunk.text,
                    self._search_query,
                )
                for chunk in terminal.chunks
            ),
        )
        same_terminal = (
            self._output_terminal_id == terminal.terminal_id
            and self._output_session_key == self._session_key
        )
        same_width = self._output_render_width == render_width
        previous = self._output_signatures
        if same_terminal and same_width and not style_changed and signatures == previous:
            header.update(self._header(terminal))
            log.auto_scroll = follow
            return
        was_at_end = log.is_vertical_scroll_end
        scroll_y = log.scroll_y
        should_follow = follow and (not same_terminal or was_at_end)
        log.auto_scroll = False
        if (
            same_terminal
            and same_width
            and not style_changed
            and len(previous) > 1
            and bool(self._row_visual_offsets)
            and signatures[: len(previous)] == previous
        ):
            rows = [
                row for chunk in terminal.chunks[len(previous) - 1:]
                for row in self._chunk_renderables(chunk)
            ]
        else:
            log.clear()
            self._row_visual_offsets = []
            self._match_rows = []
            rows = self._terminal_rows(terminal)
        query = self._search_query.lower()
        for row in rows:
            if query and query in row.plain.lower():
                self._match_rows.append(len(self._row_visual_offsets))
            self._row_visual_offsets.append(len(log.lines))
            log.write(row, width=render_width, scroll_end=False)
        if not self._match_rows:
            self._match_index = -1
        elif self._match_index < 0 or self._match_index >= len(self._match_rows):
            self._match_index = 0
        header.update(self._header(terminal))
        if should_follow:
            log.scroll_end(animate=False, immediate=True, x_axis=False)
            log.scroll_to(x=0, animate=False, immediate=True)
        elif same_terminal:
            log.scroll_to(x=0, y=scroll_y, animate=False, immediate=True, force=True)
        else:
            log.scroll_home(animate=False, immediate=True, x_axis=True, y_axis=True)
        log.auto_scroll = follow
        self._output_terminal_id = terminal.terminal_id
        self._output_session_key = self._session_key
        self._output_signatures = signatures
        self._output_render_width = render_width

    def reflow(self, *, follow: bool) -> bool:
        log = self.query_one("#terminal-output", TerminalLog)
        if not log.is_on_screen or log.size.width < 24:
            return False
        self._render_selected(follow)
        return True

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if event.data_table.id != "terminal-list" or event.row_key is None:
            return
        self._selected_terminal_id = str(event.row_key.value)
        self._render_selected(bool(getattr(self.app, "follow", True)))

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        if event.data_table.id == "terminal-list":
            self.query_one("#terminal-output", TerminalLog).focus()

    def action_search(self) -> None:
        search = self.query_one("#terminal-search", Input)
        search.remove_class("settled")
        self.screen.set_focus(search)

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id != "terminal-search":
            return
        self._search_query = event.value
        self._match_index = -1
        self._output_signatures = ()
        self._render_selected(bool(getattr(self.app, "follow", True)))

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "terminal-search":
            event.stop()
            event.input.add_class("settled")
            output = self.query_one("#terminal-output", TerminalLog)
            self.screen.set_focus(output, scroll_visible=False)
            self._scroll_to_match()

    def _scroll_to_match(self) -> None:
        if self._match_index < 0 or not self._match_rows:
            return
        logical = self._match_rows[self._match_index]
        target_y = (
            self._row_visual_offsets[logical]
            if 0 <= logical < len(self._row_visual_offsets)
            else logical
        )
        self.query_one("#terminal-output", TerminalLog).scroll_to(
            y=target_y,
            animate=False,
            immediate=True,
            force=True,
        )

    def next_match(self, direction: int) -> bool:
        if not self._match_rows:
            return False
        self._match_index = (self._match_index + direction) % len(self._match_rows)
        terminal = self._terminals.get(self._selected_terminal_id)
        self.query_one("#terminal-header", Static).update(self._header(terminal))
        self._scroll_to_match()
        return True

    def focus_transcript(self) -> None:
        target = (
            self.query_one("#terminal-output", TerminalLog)
            if len(self._terminals) <= 1
            else self.query_one("#terminal-list", DataTable)
        )
        self.screen.set_focus(target, scroll_visible=False)

    def back(self) -> bool:
        search = self.query_one("#terminal-search", Input)
        output = self.query_one("#terminal-output", TerminalLog)
        if search.has_focus:
            search.add_class("settled")
            self.screen.set_focus(output, scroll_visible=False)
            return True
        if output.has_focus and len(self._terminals) > 1:
            self.screen.set_focus(self.query_one("#terminal-list", DataTable), scroll_visible=False)
            return True
        return False
