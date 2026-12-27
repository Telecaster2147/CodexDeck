"""Quota row styling, detail rendering and available actions."""

from __future__ import annotations

import os

from codexdeck.presentation.tui.theme import state_colors
from codexdeck.utils import operator_text, redact_sensitive
from rich.text import Text
from textual.widgets import Button

from codex_auto import quota
from codex_auto.homes import DEFAULT_HOME
from codex_auto.plans import plan_label

from ..panel_data import (
    percent,
    quota_style,
    status_style,
    subcell_bar,
    timestamp_label,
    translate_status,
)
from .panel_membership import update_memberships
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

    def _plan_text(self, row: quota.QuotaRow) -> Text:
        plan = row.plan_type
        progress = self._progress.get(row.name)
        stale = row.stale or bool(progress and progress.label == "查询失败")
        label = plan_label(plan, en=self._en())
        if stale and plan:
            label = "~" + label
        style = ""
        if not plan or plan == "unknown" or stale or self._outside_group(row):
            style = "dim"
        elif not (self.screen.has_class("monochrome") or self.app.no_color):
            theme = self.app.current_theme
            if plan in ("pro", "prolite", "promax"):
                style = "magenta" if theme.ansi else ("#c4b5fd" if theme.dark else "#6d28d9")
            elif plan in ("team", "business") or plan.startswith("self_serve_"):
                style = "cyan" if theme.ansi else ("#5eead4" if theme.dark else "#0f766e")
            elif plan == "free":
                style = "dim"
            else:
                style = self._semantic_style("cyan")
        return Text(label, style=style, overflow="ellipsis", no_wrap=True)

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
        absent = "N/A" if lang == "en" else "无"
        if row.short_applicable is False:
            short_cell = Text(absent, style="dim", justify="right")
        if row.week_applicable is False:
            week_cell = Text(absent, style="dim", justify="right")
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
        absent = "N/A" if en else "不适用"
        short_reset = timestamp_label(row.short_reset, lang)
        week_reset = timestamp_label(row.week_reset, lang)
        if row.short_applicable is False:
            short_reset = absent
        if row.week_applicable is False:
            week_reset = absent
        other_details = []
        for window in row.other_windows:
            value = window.remaining
            if stale and value is None:
                value = window.previous_remaining
            label = window.label if window.minutes is not None else ("Window ?" if en else "未知时长")
            reset = timestamp_label(window.reset, lang)
            other_details.append(
                f"{label} {percent(value, stale=failed or window.remaining is None)} · "
                f"{'reset' if en else '重置'} {reset}"
            )

        def safe(value: str) -> str:
            return operator_text(redact_sensitive(value), max_cells=240)

        out = Text()
        out.append(safe(row.name) + " ", style="bold")
        out.append("· ", style="dim")
        out.append("Plan " if en else "套餐 ", style="dim")
        out.append_text(self._plan_text(row))
        out.append(" · ", style="dim")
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
            if row.short_applicable is False:
                out.append(absent, style="dim")
            else:
                out.append_text(subcell_bar(
                    short, track_width=8, style=short_style, track_style=track_style, stale=short_stale,
                ))
                out.append(safe(f"  ·  reset {short_reset}" if en else f"  ·  5h 重置 {short_reset}"), style="dim")
            out.append("\n")
            out.append("Week  " if en else "周  ", style="dim")
            if row.week_applicable is False:
                out.append(absent, style="dim")
            else:
                out.append_text(subcell_bar(
                    week, track_width=8, style=week_style, track_style=track_style, stale=week_stale,
                ))
                out.append(safe(f"  ·  reset {week_reset}" if en else f"  ·  周 重置 {week_reset}"), style="dim")
            for detail in other_details:
                out.append("\n" + safe(detail), style="dim")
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
        if other_details:
            windows += " · " + " · ".join(other_details)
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
