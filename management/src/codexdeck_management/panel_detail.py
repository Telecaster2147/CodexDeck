"""Quota row styling, detail rendering and available actions."""

from __future__ import annotations

from codexdeck.presentation.tui.theme import state_colors
from rich.text import Text

from codex_auto import quota

from .panel_data import percent, quota_style, status_style, subcell_bar, translate_status


class QuotaDetailMixin:
    """Quota row styling, detail rendering and available actions."""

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
