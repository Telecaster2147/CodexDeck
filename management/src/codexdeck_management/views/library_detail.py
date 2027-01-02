"""Library detail previews and selection state."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from rich.text import Text
from textual.widgets import Button, DataTable, Select, Static

from ..library_data import Entry

_ANOMALY_SEVERE_MARKERS = (
    "不同物理正文",
    "distinct physical rollout",
    "正文缺失",
    "Rollout body missing",
)
_HEALTH_ERROR_MARKERS = (
    "缺失 SQLite 索引",
    "Missing SQLite index",
    *_ANOMALY_SEVERE_MARKERS,
)
_STALE_PATH_MARKERS = (
    "旧索引路径 ",
    "Stale index path ",
)
_NONE_VALUES = frozenset({"none", "无", "无记录"})
_META_PREFIXES = (
    "Body ",
    "正文 ",
    "Parent ",
    "父会话 ",
    "Forked from ",
    "Fork 来源 ",
    "Alias ",
    "别名 ",
    "Goal ",
    "Healthy indexes: ",
    "索引一致 Home ",
)
_GENERIC_META_KEYS = frozenset({
    "Home",
    "路径",
    "创建时间",
    "大小",
    "子代理",
    "Path",
    "Created",
    "Size",
    "Subagents",
})
_GOAL_DONE_MARKERS = frozenset({"complete", "completed", "done", "完成", "已完成"})
_GOAL_WARN_MARKERS = frozenset({"paused", "pending", "暂停", "待处理"})
_GOAL_ERR_MARKERS = frozenset({"unreadable", "无法读取", "error", "failed", "失败"})


def _append_anomaly_detail(out: Text, detail: str, tone: str, muted: str) -> None:
    """Append anomaly flag detail, dimming embedded filesystem paths."""
    sep = ", " if ", " in detail else "，"
    parts = detail.split(sep) if sep in detail else [detail]
    for idx, part in enumerate(parts):
        if idx > 0:
            out.append(sep, style=muted)
        matched = next((m for m in _STALE_PATH_MARKERS if part.startswith(m)), None)
        if matched is not None:
            out.append(matched, style=tone)
            out.append(part[len(matched) :], style=muted)
        else:
            out.append(part, style=tone)


def _split_meta_line(line: str) -> tuple[str, str, str] | None:
    """Split a detail metadata line into (key, separator, value)."""
    for prefix in _META_PREFIXES:
        if line.startswith(prefix):
            stripped = prefix.rstrip(" ")
            return stripped, prefix[len(stripped) :], line[len(prefix) :]
    for sep in ("：", ": ", " · "):
        if sep in line:
            key, val = line.split(sep, 1)
            if key in _GENERIC_META_KEYS:
                return key, sep, val
    return None


def _append_meta_line(out: Text, line: str, colors: Mapping[str, str]) -> None:
    """Style a single metadata line with muted keys and clear semantic values."""
    muted = colors["muted"]
    text = colors["text"]
    if line.startswith(("仅初始化元数据", "Initialization metadata only")):
        out.append(line, style=muted)
        return
    split = _split_meta_line(line)
    if split is None:
        out.append(line, style=text)
        return
    key, sep, val = split
    out.append(key + sep, style=muted)
    if key in {"Body", "正文"} and " · " in val:
        path_part, size_part = val.rsplit(" · ", 1)
        out.append(path_part, style=muted if path_part in _NONE_VALUES else text)
        out.append(" · ", style=muted)
        out.append(size_part, style=f"bold {text}")
        return
    if key in {"Healthy indexes:", "索引一致 Home"}:
        tokens = val.split(" ", 1)
        count = tokens[0]
        count_tone = colors["success"] if count.isdigit() and int(count) > 0 else muted
        out.append(count, style=f"bold {count_tone}" if count_tone != muted else muted)
        if len(tokens) > 1:
            out.append(" " + tokens[1], style=muted)
        return
    if key == "Goal":
        if val in _NONE_VALUES:
            out.append(val, style=muted)
            return
        gsep = "; " if "; " in val else "；"
        items = val.split(gsep)
        for i, item in enumerate(items):
            if i > 0:
                out.append(gsep, style=muted)
            fields = item.split(" · ")
            if len(fields) >= 2:
                out.append(fields[0], style=text)
                out.append(" · ", style=muted)
                status = fields[1]
                low = status.casefold()
                if low in _GOAL_DONE_MARKERS:
                    status_tone = colors["success"]
                elif low in _GOAL_WARN_MARKERS:
                    status_tone = colors["warning"]
                elif low in _GOAL_ERR_MARKERS:
                    status_tone = colors["error"]
                else:
                    status_tone = colors["info"]
                out.append(status, style=status_tone)
                for extra in fields[2:]:
                    out.append(" · ", style=muted)
                    out.append(extra, style=text)
            else:
                out.append(item, style=text)
        return
    out.append(val, style=muted if val in _NONE_VALUES else text)


def _extract_anomaly_lines(summary: str) -> list[str]:
    """Return anomaly lines between the thread UUID line and the blank divider."""
    lines = summary.splitlines()
    out: list[str] = []
    for line in lines[2:]:
        if line == "":
            break
        out.append(line)
    return out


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
        self._detail_healthy = ""
        self._detail_suggestion = ""
        self.query_one("#library-detail", Static).update(Text(hint))
        health = self.query_one("#library-health", Static)
        health.update("")
        health.display = False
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
        focus_inspector: bool = True,
    ) -> None:
        self._cancel_auto_preview()
        if seq is None:
            self._preview_seq += 1
            seq = self._preview_seq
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
        muted = colors["muted"]
        lines = summary.splitlines()
        out = Text()
        in_anomalies = False
        for idx, line in enumerate(lines):
            if idx > 0:
                out.append("\n")
            if idx == 0:
                out.append(line, style="bold")
            elif idx == 1:
                out.append(line, style=muted)
                in_anomalies = True
            elif in_anomalies:
                if line == "":
                    in_anomalies = False
                else:
                    severe = any(marker in line for marker in _ANOMALY_SEVERE_MARKERS)
                    tone = colors["error"] if severe else colors["warning"]
                    marker = "✗ " if severe else "⚠ "
                    if " · " in line:
                        home_name, detail = line.split(" · ", 1)
                        out.append(marker, style=f"bold {tone}")
                        out.append(home_name, style=f"bold {colors['text']}" if severe else colors["text"])
                        out.append(" · ", style=muted)
                        _append_anomaly_detail(out, detail, tone, muted)
                    else:
                        out.append(marker + line, style=f"bold {tone}")
            else:
                _append_meta_line(out, line, colors)
        if suggestion:
            if lines:
                out.append("\n")
            out.append(suggestion, style=f"bold {colors['info']}")
        return out

    def _format_health(self, healthy: str, summary: str) -> Text:
        colors = self._table_colors()
        muted = colors["muted"]
        text = colors["text"]
        rows: list[tuple[str, str, str]] = []
        for line in _extract_anomaly_lines(summary):
            if line.startswith(("Fork deps:", "Fork 依赖：")) or " · " not in line:
                continue
            home_name, detail = line.split(" · ", 1)
            kind = "error" if any(m in detail for m in _HEALTH_ERROR_MARKERS) else "warning"
            rows.append((kind, home_name, detail))
        for home_name in healthy.splitlines():
            clean = home_name.strip()
            if clean:
                rows.append(("ok", clean, ""))
        out = Text()
        for idx, (kind, home_name, detail) in enumerate(rows):
            if idx > 0:
                out.append("\n")
            if kind == "ok":
                out.append("✓ ", style=f"bold {colors['success']}")
                out.append(home_name, style=text)
            elif kind == "error":
                out.append("✗ ", style=f"bold {colors['error']}")
                out.append(home_name, style=text)
                out.append(" · ", style=muted)
                _append_anomaly_detail(out, detail, colors["error"], muted)
            else:
                out.append("⚠ ", style=f"bold {colors['warning']}")
                out.append(home_name, style=text)
                out.append(" · ", style=muted)
                _append_anomaly_detail(out, detail, colors["warning"], muted)
        return out

    def _render_detail_body(self) -> None:
        if not self.is_mounted or not self._detail_summary:
            return
        self.query_one("#library-detail", Static).update(
            self._format_detail(self._detail_summary, self._detail_suggestion)
        )
        health_text = self._format_health(self._detail_healthy, self._detail_summary)
        self.query_one("#library-health", Static).update(health_text)
        self.query_one("#library-health-toggle", Button).disabled = not health_text.plain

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
        self._detail_healthy = healthy
        self._detail_suggestion = suggestion
        self._render_detail_body()
        health = self.query_one("#library-health", Static)
        health.display = False
        self._update_health_toggle_label()
        resume_node = self.query_one("#library-resume", Static)
        resume_node.update(Text(self._command))
        resume_node.display = bool(self._command)
        self.query_one("#library-copy-id", Button).disabled = False
        self.query_one("#library-copy-resume", Button).disabled = item.path is None or not self._command
        area = self.query_one("#library-area")
        if focus_inspector and self.display and self.app.focused is self.query_one(DataTable):
            area.set_class(not self._is_wide(), "show-details")
            scroll = self.query_one("#library-inspector-scroll")
            scroll.scroll_home(animate=False)
            scroll.focus()
        elif self._is_wide():
            area.remove_class("show-details")
