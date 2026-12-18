"""Quota row styling, detail rendering and available actions."""

from __future__ import annotations

from codexdeck.presentation.tui.theme import state_colors
from codexdeck.utils import operator_text, redact_sensitive
from rich.text import Text

from codex_auto import quota

from .panel_data import (
    percent,
    quota_style,
    status_style,
    subcell_bar,
    timestamp_label,
    translate_status,
)
from .panel_single import extra_detail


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
