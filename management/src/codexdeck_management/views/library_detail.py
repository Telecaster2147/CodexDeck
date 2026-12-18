"""Library detail previews and selection state."""

from __future__ import annotations

from pathlib import Path

from rich.text import Text
from textual.widgets import Button, Select, Static

from ..library_data import Entry


class LibraryDetailMixin:
    """Library detail previews and selection state."""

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
