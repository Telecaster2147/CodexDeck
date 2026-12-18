"""F4 maintenance page and structured review screens for library operations."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from uuid import UUID

from codexdeck.presentation.tui.theme import state_colors
from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.screen import ModalScreen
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
    state_label,
)
from .maintenance_guidance import next_steps, result_heading
from .maintenance_history_view import HISTORY_TOOLS, RECOVERY_TOOL, history_lines, recovery_lines
from .page_help import GuideDialog
from .panel_common import MarkedCheckbox
from .sessions import fmt_size
from .tasks import busy, submit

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


def _theme_colors(widget) -> Mapping[str, str]:
    try:
        theme = widget.app.current_theme
        return state_colors(theme.dark, theme.name)
    except Exception:
        return state_colors(True)


def _is_monochrome(widget) -> bool:
    try:
        return widget.app.default_screen.has_class("monochrome") or bool(
            getattr(widget.app, "no_color", False)
        )
    except Exception:
        return False


def _app_lang(widget, explicit: str | None = None) -> str:
    if explicit is not None:
        return normalize_lang(explicit)
    try:
        return normalize_lang(getattr(widget.app, "language", "zh"))
    except LookupError:
        return "zh"


def _refresh_select_options(selector: Select, options: list[tuple[str, str]], target: str) -> None:
    with selector.prevent(Select.Changed):
        selector.set_options(options)
        selector.value = target
        label = next((prompt for prompt, value in options if value == target), "")
        try:
            selector.query_one("SelectCurrent").update(label)
        except NoMatches:
            pass


def _result_homes(rows: list, checked_ok: str) -> list[str]:
    lines = []
    for row in rows:
        if isinstance(row, str):
            lines.append(f"  {row}")
        elif isinstance(row, dict) and row.get("codex_home"):
            counts = ", ".join(
                f"{key} {value}"
                for key, value in row.items()
                if isinstance(value, int) and value and not isinstance(value, bool)
            )
            lines.append(f"  {row['codex_home']} · {counts or checked_ok}")
    return lines


def status_text(rows: list[dict], lang: str = "zh") -> str:
    norm = normalize_lang(lang)
    strings = MAINT[norm]
    lines: list[str] = []
    for row in rows:
        lines.append(f"{op_label(row['op'], norm)} · {state_label(row['state'], norm)}")
        if row.get("error"):
            lines.append(row["error"])
        result = row.get("result")
        if isinstance(result, dict):
            for key, label in (
                ("deleted", strings["result_deleted"]),
                ("saved", strings["result_saved"]),
            ):
                if key in result:
                    value = result[key]
                    if key == "saved":
                        sign = "-" if value < 0 else ""
                        value = f"{sign}{fmt_size(abs(value))}"
                    lines.append(f"  {label}: {value}")
            lines.extend(
                f"  {strings['result_retained']} {path}" for path in result.get("retained", [])
            )
            if row["op"] == "vacuum":
                lines.extend(
                    f"  {item['path']} · {item['error']}"
                    for item in result.get("targets", []) if item.get("error")
                )
            else:
                for item in result.get("failed", []):
                    tid = item.get("id", strings["session_fallback"])
                    err = item.get("error", strings["failed_fallback"])
                    lines.append(f"  {tid} · {err}")
            if row["op"] in HISTORY_TOOLS:
                lines.extend(f"  {line}" for line in history_lines(row["op"], result, norm))
            elif row["op"] == RECOVERY_TOOL:
                lines.extend(f"  {line}" for line in recovery_lines(result, norm))
            else:
                lines.extend(_result_homes(result.get("homes", []), strings["checked_ok"]))
            remaining = result.get("remaining_candidates")
            if remaining:
                lines.append(f"  {strings['remaining_candidates']} {remaining['target_count']}")
            lines.extend(
                f"  {strings['remaining_confirmed']} {tid}"
                for tid in result.get("remaining_confirmed_targets", [])
            )
        elif isinstance(result, list):
            lines.extend(_result_homes(result, strings["checked_ok"]))
    return "\n".join(lines)


def describe(plan: dict, lang: str = "zh") -> str:
    norm = normalize_lang(lang)
    strings = MAINT[norm]
    step = plan["step"]
    operation = step["op"]
    lines = [op_label(operation, norm)]
    if operation in backend.PRUNE or operation == "prune-subagents":
        lines.append(op_description(operation, norm))
    if operation == "prune":
        lines.append(prune_hint(norm, bool(step.get("home"))))
    for path in plan["scope"]:
        lines.append(f"  Home {path}")
    lines.extend(f"  ✗ {issue}" for issue in plan["issues"])
    estimate = plan.get("estimate", {})
    if estimate:
        if norm == "zh":
            lines.append(
                f"  {estimate['target_count']} 条 · {estimate['files']} 个实际文件 · "
                f"去重后 {fmt_size(estimate['bytes'])}"
            )
        else:
            lines.append(
                f"  {estimate['target_count']} target(s) · {estimate['files']} file(s) · "
                f"deduped {fmt_size(estimate['bytes'])}"
            )
    details = plan.get("details")
    for row in backend.library_rows(details):
        if operation in backend.PRUNE | {"delete", "prune-subagents"}:
            if operation == "prune-subagents" and row.get("review_count"):
                count = row["review_count"]
                lines.append(f"  含附属 Guardian Review {count} 条" if norm == "zh"
                             else f"  Includes {count} attached Guardian Reviews")
            lines.extend(f"  {item['id']} · {item['category']}" for item in row.get("targets", []))
            lines.extend(
                f"  [protected] {tid} · {reason}"
                for tid, reason in row.get("skipped_shared", {}).items()
            )
            if row.get("protected"):
                summary = ", ".join(f"{key} {value}" for key, value in row["protected"].items())
                lines.append(f"  [protected] {summary}")
        elif operation == "clean":
            for item in [*row["targets"], *row["blockers"]]:
                home_name = item["home"] or strings["home_unknown"]
                lines.append(
                    f"  {home_name} · PID {item['pid']} · {item['client']} · {item['reason']}"
                )
        elif operation == "sync":
            source = row.get("source")
            if source:
                lines.append(f"  {strings['sync_source']} {source}")
                lines.extend(
                    f"  {strings['sync_target']} {path}"
                    for path in row["homes"] if path != source
                )
            for item in row["links"]:
                if norm == "zh":
                    verb = "保留原目录并建立链接" if item["preserve_directory"] else "建立链接"
                    lines.append(
                        f"  {verb} {item['entry']} → {item['root']} · 合入 {len(item['files'])} 个文件"
                    )
                else:
                    verb = "Keep dir & link" if item["preserve_directory"] else "Link"
                    lines.append(
                        f"  {verb} {item['entry']} -> {item['root']} · merge {len(item['files'])} file(s)"
                    )
            for name, count in row["missing_indexes"].items():
                if norm == "zh":
                    lines.append(f"  {name} · 现有索引缺失 {count}")
                else:
                    lines.append(f"  {name} · missing indexes {count}")
            if norm == "zh":
                mode = "全量补齐" if row["with_subagent_history"] else "按需补齐"
                lines.append(f"  更新本地索引、别名与 Goal · {mode}子代理分页历史")
            else:
                mode = "full backfill" if row["with_subagent_history"] else "on-demand"
                lines.append(f"  Update local indexes, aliases & Goals · {mode} subagent history")
        elif operation == "align":
            if norm == "zh":
                lines.append(
                    f"  {row['codex_home']} · 缺项 {row.get('missing_indexes', 0)} · "
                    f"别名 {row.get('thread_names_pending', 0)} · "
                    f"路径/归档 {row.get('rollout_locations', 0)} · Goal {row.get('goals', 0)} · "
                    f"可见性 {row.get('total_pending_fixes', 0)}"
                )
                if row.get("rollout_fixes"):
                    lines.append(
                        f"  将修改 {len(row['rollout_fixes'])} 个 JSONL 的首行，可能影响共享正文。"
                    )
            else:
                lines.append(
                    f"  {row['codex_home']} · missing {row.get('missing_indexes', 0)} · "
                    f"names {row.get('thread_names_pending', 0)} · "
                    f"paths {row.get('rollout_locations', 0)} · Goals {row.get('goals', 0)} · "
                    f"visibility {row.get('total_pending_fixes', 0)}"
                )
                if row.get("rollout_fixes"):
                    lines.append(
                        f"  Will update line 1 of {len(row['rollout_fixes'])} JSONL file(s) "
                        "(may affect shared threads)."
                    )
        elif operation == "repair-spawn-index":
            if norm == "zh":
                lines.append(
                    f"  {row['codex_home']} · 索引 {row['rows']} · 父子关系 {row['edges']} · "
                    f"分页历史 {row['history']} · 冲突保留 {row['conflicts']}"
                )
            else:
                lines.append(
                    f"  {row['codex_home']} · rows {row['rows']} · edges {row['edges']} · "
                    f"history {row['history']} · conflicts {row['conflicts']}"
                )
        elif operation == "vacuum":
            for item in row["targets"]:
                current = fmt_size(item["bytes"])
                if "wal_bytes" in item:
                    current += f" (WAL {fmt_size(item['wal_bytes'])})"
                if norm == "zh":
                    lines.append(
                        f"  {item['path']} · 当前 {current} · "
                        f"估计回收 {fmt_size(item['estimated_reclaim'])}"
                    )
                else:
                    lines.append(
                        f"  {item['path']} · size {current} · "
                        f"est. reclaim {fmt_size(item['estimated_reclaim'])}"
                    )
        elif operation in HISTORY_TOOLS:
            lines.extend(f"  {line}" for line in history_lines(operation, row, norm))
        elif operation == RECOVERY_TOOL:
            lines.extend(f"  {line}" for line in recovery_lines(row, norm))
        elif operation == "dedup-installs":
            if norm == "zh":
                lines.append(
                    f"  {len(row['targets'])} 个允许的安装文件 · "
                    f"预计回收 {fmt_size(row['estimated_reclaim'])}"
                )
            else:
                lines.append(
                    f"  {len(row['targets'])} eligible install file(s) · "
                    f"est. reclaim {fmt_size(row['estimated_reclaim'])}"
                )
            files_label, estimate_label = (
                ("个文件", "预计回收") if norm == "zh" else ("file(s)", "est. reclaim")
            )
            lines.extend(
                f"  {item['version']} · {item['files']} {files_label} · "
                f"{estimate_label} {fmt_size(item['estimated_reclaim'])}"
                for item in row.get("versions", [])
            )
            lines.extend(f"  {item['path']} ← {item['source']}" for item in row["targets"])
    if plan.get("cli_preview") and plan.get("cli"):
        lines.append(f"  {strings['cli_preview_prefix']}: $ {plan['cli_preview']}")
        lines.append(f"  {strings['cli_exec_prefix']}: $ {plan['cli']}")
    elif plan.get("cli"):
        lines.append(f"  {strings['cli_prefix']}: $ {plan['cli']}")
    return "\n".join(lines)


def _plan_metrics(plans: list[dict]) -> dict[str, int]:
    homes: set[str] = set()
    targets = 0
    files = 0
    reclaim_bytes = 0
    for plan in plans:
        homes.update(plan.get("scope", []))
        estimate = plan.get("estimate") or {}
        op = plan["step"]["op"]
        if estimate:
            targets += int(estimate.get("target_count", 0))
            files += int(estimate.get("files", 0))
            reclaim_bytes += int(estimate.get("bytes", 0))
            continue
        for row in backend.library_rows(plan.get("details")):
            if op == "clean":
                targets += len(row.get("targets", []))
            elif op == "vacuum":
                v_targets = row.get("targets", [])
                targets += len(v_targets)
                files += len(v_targets)
                reclaim_bytes += sum(int(item.get("estimated_reclaim", 0)) for item in v_targets)
            elif op == "dedup-installs":
                d_targets = row.get("targets", [])
                targets += len(d_targets)
                files += len(d_targets)
                reclaim_bytes += int(row.get("estimated_reclaim", 0))
            elif op == "sync":
                targets += len(row.get("links", [])) + sum(
                    int(count) for count in row.get("missing_indexes", {}).values()
                )
                files += sum(len(item.get("files", [])) for item in row.get("links", []))
            elif op == "align":
                targets += sum(
                    int(row.get(key, 0) or 0)
                    for key in (
                        "missing_indexes",
                        "thread_names_pending",
                        "rollout_locations",
                        "goals",
                        "subagent_history_pending",
                        "total_pending_fixes",
                    )
                )
                files += len(row.get("rollout_fixes", []))
            elif op == "repair-spawn-index":
                targets += sum(int(row.get(key, 0) or 0) for key in ("rows", "edges", "history"))
    return {
        "steps": len(plans),
        "homes": len(homes),
        "targets": targets,
        "files": files,
        "bytes": reclaim_bytes,
    }


def _collect_protected(plans: list[dict], readonly: bool, lang: str) -> list[str]:
    norm = normalize_lang(lang)
    strings = MAINT[norm]
    notices: list[str] = []
    for plan in plans:
        op = plan["step"]["op"]
        for row in backend.library_rows(plan.get("details")):
            if op in backend.PRUNE | {"delete", "prune-subagents"}:
                for tid, reason in row.get("skipped_shared", {}).items():
                    notices.append(f"• {tid} · {reason}")
                if row.get("protected"):
                    summary = ", ".join(
                        f"{key}: {value}" for key, value in row["protected"].items()
                    )
                    prefix = "受保护类别" if norm == "zh" else "Protected categories"
                    notices.append(f"• {prefix}: {summary}")
            elif op == "align" and row.get("rollout_fixes"):
                count = len(row["rollout_fixes"])
                notices.append(
                    f"• 将修改 {count} 个 JSONL 首行（可能影响共享会话正文）。"
                    if norm == "zh"
                    else f"• Will update line 1 of {count} JSONL file(s) (may affect shared threads)."
                )
    if any(
        item["step"]["op"] == "prune-empty" and not item.get("estimate", {}).get("target_count")
        for item in plans
    ):
        notices.append(f"• {strings['empty_readonly_note']}")
    if not readonly and any(item["step"]["op"] == "clean" for item in plans):
        notices.append(f"• {strings['clean_warning']}")
    return list(dict.fromkeys(notices))


def _format_step_detail(
    plan: dict,
    lang: str,
    *,
    colors: Mapping[str, str] | None = None,
) -> Text:
    norm = normalize_lang(lang)
    palette = colors or state_colors(True)
    text = Text()
    lines = describe(plan, lang=norm).splitlines()
    # Skip line 0 (title) and trailing CLI lines (rendered separately in .plan-cli).
    cli_prefixes = tuple(
        f"  {MAINT[norm][key]}: $"
        for key in ("cli_prefix", "cli_preview_prefix", "cli_exec_prefix")
    )
    body_lines = [
        line for line in lines[1:]
        if not line.startswith(cli_prefixes)
    ]
    if not body_lines:
        body_lines = [f"  {MAINT[norm]['checked_ok']}"]
    for idx, line in enumerate(body_lines):
        if idx:
            text.append("\n")
        stripped = line.lstrip()
        if stripped.startswith("✗"):
            text.append(line, style=f"bold {palette['error']}")
        elif stripped.startswith("[protected]"):
            text.append(line, style=palette["warning"])
        elif stripped.startswith("Home "):
            text.append(line, style=palette["info"])
        else:
            text.append(line)
    return text


def _format_plan_cli(plan: dict, lang: str) -> str:
    strings = MAINT[normalize_lang(lang)]
    if plan.get("cli_preview") and plan.get("cli"):
        return (
            f"{strings['cli_preview_prefix']}: $ {plan['cli_preview']}\n"
            f"{strings['cli_exec_prefix']}: $ {plan['cli']}"
        )
    if plan.get("cli"):
        return f"{strings['cli_prefix']}: $ {plan['cli']}"
    return ""


def _info_only_plan(plan: dict) -> bool:
    return plan["step"]["op"] == "history-stats"


def _zero_target_plan(plan: dict) -> bool:
    operation = plan["step"]["op"]
    if operation == "history-stats":
        return False
    if operation in {"prune-history", RECOVERY_TOOL}:
        return not (plan.get("details") or {}).get("targets")
    if operation in backend.PRUNE | {"delete", "prune-subagents"}:
        return plan.get("estimate", {}).get("target_count") == 0
    details = plan.get("details")
    if operation in {"clean", "dedup-installs", "vacuum"}:
        return isinstance(details, dict) and not details.get("targets")
    rows = backend.library_rows(details)
    if not rows:
        return False
    if operation == "align":
        return all(
            sum(
                int(row.get(key, 0) or 0)
                for key in (
                    "missing_indexes",
                    "thread_names_pending",
                    "rollout_locations",
                    "goals",
                    "subagent_history_pending",
                    "total_pending_fixes",
                )
            )
            == 0
            for row in rows
        )
    if operation == "repair-spawn-index":
        return all(
            sum(int(row.get(key, 0) or 0) for key in ("rows", "edges", "history")) == 0
            for row in rows
        )
    return False


def _readonly_plan(plan: dict) -> bool:
    return _info_only_plan(plan) or _zero_target_plan(plan)


class PlanScreen(ModalScreen[str]):
    CSS_PATH = "maintenance.tcss"
    BINDINGS = [
        Binding("escape", "cancel", "返回", show=False),
        Binding("r", "retry", "重新预览", show=False),
    ]

    def __init__(self, plans: list[dict], phrase: str, *, lang: str | None = None):
        super().__init__()
        self.plans = plans
        self._explicit_lang = lang
        self.blocked = any(item["issues"] for item in plans)
        self.readonly = all(_readonly_plan(item) for item in plans)
        self.no_targets = (
            not self.blocked
            and not all(_info_only_plan(item) for item in plans)
            and all(_zero_target_plan(item) for item in plans)
        )
        self.phrase = "" if self.readonly else phrase

    def _lang(self) -> str:
        return _app_lang(self, self._explicit_lang)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "retry" and isinstance(self.focused, Input):
            return False
        return True

    def action_cancel(self) -> None:
        self.dismiss("cancel")

    def action_retry(self) -> None:
        self.dismiss("retry")

    def compose(self) -> ComposeResult:
        lang = self._lang()
        strings = MAINT[lang]
        metrics = _plan_metrics(self.plans)

        if self.blocked:
            badge_label, badge_class = strings["badge_blocked"], "badge-blocked"
        elif self.no_targets:
            badge_label, badge_class = strings["badge_noop"], "badge-readonly"
        elif self.readonly:
            badge_label, badge_class = strings["badge_readonly"], "badge-readonly"
        elif self.phrase:
            badge_label, badge_class = strings["badge_confirm"], "badge-confirm"
        else:
            badge_label, badge_class = strings["badge_ready"], "badge-ready"

        summary_parts = [
            strings["summary_steps"].format(count=metrics["steps"]),
            strings["summary_homes"].format(count=metrics["homes"]),
        ]
        if all(plan["step"]["op"] not in (*HISTORY_TOOLS, RECOVERY_TOOL) for plan in self.plans):
            summary_parts.extend([
                strings["summary_targets"].format(count=metrics["targets"]),
                strings["summary_files"].format(count=metrics["files"]),
                strings["summary_reclaim"].format(size=fmt_size(metrics["bytes"])),
            ])
        summary_text = Text(" · ".join(summary_parts))

        blockers = [
            issue
            for item in self.plans
            for issue in item.get("issues", [])
        ]
        protected = _collect_protected(self.plans, self.readonly, lang)

        colors = _theme_colors(self)
        with Vertical(id="plan-dialog"):
            with Horizontal(id="plan-header"):
                yield Static(strings["plan_title"], classes="plan-title")
                yield Static(badge_label, id="plan-badge", classes=badge_class, markup=False)
            with VerticalScroll(id="plan-body"):
                yield Static(summary_text, id="plan-summary")
                tips = next_steps(self.plans, lang)
                if self.no_targets:
                    if all(p["step"]["op"] in backend.PRUNE | {"delete", "prune-subagents"}
                           for p in self.plans):
                        tips.insert(0, "No eligible sessions to delete." if lang == "en" else "本次没有可删除的会话。")
                    elif not tips:
                        tips.insert(0, strings["noop_note"])
                if tips:
                    yield Static(Text("\n".join(tips)), id="plan-next", classes="plan-protected-item")
                if blockers:
                    with Vertical(id="plan-blockers"):
                        yield Static(strings["blockers_title"], id="plan-blockers-title", markup=False)
                        for issue in dict.fromkeys(blockers):
                            yield Static(f"✗ {issue}", classes="plan-blocker-item", markup=False)
                if protected:
                    with Vertical(id="plan-protected"):
                        yield Static(strings["protected_title"], id="plan-protected-title", markup=False)
                        for line in protected:
                            yield Static(line, classes="plan-protected-item", markup=False)
                if self.phrase and not self.blocked:
                    yield Static(
                        strings["phrase_prompt"].format(phrase=self.phrase),
                        id="plan-phrase-prompt",
                        markup=False,
                    )
                for idx, plan in enumerate(self.plans, 1):
                    op = plan["step"]["op"]
                    step_badge = (
                        strings["badge_blocked"]
                        if plan.get("issues")
                        else (
                            strings["badge_readonly"]
                            if _info_only_plan(plan)
                            else (
                                strings["badge_noop"]
                                if _zero_target_plan(plan)
                                else strings["badge_ready"]
                            )
                        )
                    )
                    with Vertical(classes="plan-step-card"):
                        yield Static(
                            f"{idx}. {op_label(op, lang)}  {step_badge}",
                            classes="plan-step-title",
                            markup=False,
                        )
                        yield Static(_format_step_detail(plan, lang, colors=colors), classes="plan-step-detail")
                        if cli_text := _format_plan_cli(plan, lang):
                            yield Static(cli_text, classes="plan-cli", markup=False)
            if self.phrase:
                with Horizontal(id="plan-phrase-row", classes="blocked" if self.blocked else ""):
                    yield Static(
                        strings["phrase_input"], id="plan-phrase-label",
                    )
                    yield Input(placeholder=self.phrase, id="plan-phrase", disabled=self.blocked)
                    yield Static(strings["phrase_locked"], id="plan-phrase-state", markup=False)
            with Horizontal(classes="plan-buttons"):
                yield Button(f"{strings['btn_cancel']} (Esc)", id="plan-cancel")
                yield Button(f"{strings['btn_retry']} (r)", id="plan-retry")
                yield Button(
                    strings["btn_apply"],
                    id="plan-apply",
                    variant="warning",
                    disabled=self.blocked or self.readonly or bool(self.phrase),
                )

    def on_mount(self) -> None:
        self._update_size_class(self.app.size.width)
        if self.phrase and not self.blocked:
            self.query_one("#plan-phrase", Input).focus()
        else:
            self.query_one("#plan-cancel", Button).focus()

    def on_resize(self, event: events.Resize) -> None:
        self._update_size_class(event.size.width)

    def _update_size_class(self, width: int) -> None:
        self.set_class(width < 76, "narrow")
        self.set_class(_is_monochrome(self), "monochrome")

    @on(Input.Changed, "#plan-phrase")
    def phrase_changed(self, event: Input.Changed) -> None:
        matched = not self.blocked and event.value.strip() == self.phrase
        self.query_one("#plan-apply", Button).disabled = (
            self.blocked or self.readonly or not matched
        )
        strings = MAINT[self._lang()]
        state_widget = self.query_one("#plan-phrase-state", Static)
        state_widget.update(strings["phrase_unlocked"] if matched else strings["phrase_locked"])
        state_widget.set_class(matched, "unlocked")

    @on(Button.Pressed)
    def choose(self, event: Button.Pressed) -> None:
        if event.button.id in {"plan-cancel", "plan-retry", "plan-apply"}:
            self.dismiss(event.button.id.removeprefix("plan-"))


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
        Binding("c", "toggle_config_tab", "Shared Config", show=False),
        Binding("escape", "return_tools", "Maintenance Tools", show=False),
    ]

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action in {"rescan", "preview_combo", "preview_single", "toggle_config_tab", "open_config_sync"} and isinstance(
            self.app.focused, Input
        ):
            return False
        if action in {"preview_combo", "preview_single"} and self._active_tab != "tools":
            return False
        if action == "return_tools":
            return self._active_tab == "config"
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
        with VerticalScroll(id="maintenance-layout"):
            with Horizontal(id="maintenance-columns"):
                with Vertical(id="maintenance-left"):
                    with Vertical(id="maintenance-scope-card", classes="maintenance-card"):
                        yield Static(strings["scope_title"], id="maintenance-scope-title", classes="card-title")
                        yield Static(strings["scope_hint"], id="maintenance-scope-hint", classes="card-hint")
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
                        yield Static(strings["combo_hint"], id="maintenance-combo-hint", classes="card-hint")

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
                                op_label("dedup-installs", self._lang),
                                id="maint-label-dedup-installs",
                                classes="maint-task-label",
                            )
                            yield Button(preview_btn, id="maint-preview-dedup-installs", classes="maint-row-preview")
                        with Horizontal(classes="maint-task-row maint-history-row"):
                            yield Static(
                                op_label("prune-history", self._lang),
                                id="maint-label-prune-history",
                                classes="maint-task-label",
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
                                op_label("recover", self._lang),
                                id="maint-label-recover",
                                classes="maint-task-label",
                            )
                            yield Button(preview_btn, id="maint-preview-recover", classes="maint-row-preview")
                        with Vertical(classes="maint-restore-block"):
                            yield Static(
                                op_label("restore-history", self._lang),
                                id="maint-label-restore-history",
                                classes="maint-task-label",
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
        yield ConfigPanel(lang=self._lang, id="maintenance-config-panel")

    def on_mount(self) -> None:
        self._lang = _app_lang(self)
        self.query_one("#maintenance-config-panel", ConfigPanel).display = False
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
        if tab not in {"tools", "config"}:
            return
        self._active_tab = tab
        if not self.is_mounted:
            return
        is_config = tab == "config"
        self.query_one("#maint-tab-tools", Button).set_class(not is_config, "active")
        self.query_one("#maint-tab-config", Button).set_class(is_config, "active")
        self.query_one("#maintenance-layout").display = not is_config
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
            if is_config:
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
            if home.is_on_screen and not home.disabled:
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
        self.query_one("#maintenance-scope-title", Static).update(strings["scope_title"])
        self.query_one("#maintenance-scope-hint", Static).update(strings["scope_hint"])
        self.query_one("#maintenance-rescan", Button).label = strings["rescan"]
        self.query_one("#maintenance-combo-title", Static).update(strings["tasks_title"])
        self.query_one("#maintenance-combo-hint", Static).update(strings["combo_hint"])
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
            self.query_one(f"#maint-label-{op}", Static).update(op_label(op, self._lang))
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
        return tuple(MAINT[norm]["footer_hints"])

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
            self.query_one("#maintenance-status", Static).update(Text(rendered))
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
        if self._status_key is not None:
            self.query_one("#maintenance-status", Static).update(Text(strings[self._status_key]))
            return
        if self._status_raw is not None:
            self.query_one("#maintenance-status", Static).update(Text(self._status_raw))
            return
        if self._last_rows is not None:
            self.query_one("#maintenance-status", Static).update(
                Text(status_text(self._last_rows, lang=self._lang))
            )
            return
        if self._last_previous and self._last_previous.get("steps"):
            text = strings["last_run_heading"] + "\n" + status_text(
                self._last_previous["steps"], lang=self._lang
            )
            self.query_one("#maintenance-status", Static).update(Text(text))
            return
        self.query_one("#maintenance-status", Static).update(Text(strings["summary_empty"]))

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

    def action_rescan(self) -> None:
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
        if self._active_tab == "config":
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
        op = self._active_tool
        self.query_one("#maintenance-step-guide-name", Static).update(op_label(op, self._lang))

        lines: list[str] = []
        if op == "sync" and blocked:
            lines.append(strings["sync_main"])
        elif op == "restore-history" and not selected_home:
            lines.append(strings["history_restore_scope"])
        elif op in PRUNE_TOOLS:
            lines.append(prune_hint(self._lang, bool(selected_home)))
        lines.append(op_description(op, self._lang))

        if op in _HISTORY_CACHE_TOOLS:
            lines.append(strings["step_guide_safety_history"])
        elif op in PRUNE_TOOLS:
            lines.append(strings["step_guide_safety_prune"])
        elif op in {"sync", "align"}:
            lines.append(strings["step_guide_safety_sync"])
        elif op in {"clean", "vacuum"}:
            lines.append(strings["step_guide_safety_combo"])
        else:
            lines.append(strings["step_guide_safety_default"])
        self.query_one("#maintenance-step-guide-body", Static).update("\n".join(lines))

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
        if name == "maint-tab-tools":
            event.stop()
            self.switch_tab("tools")
            return
        if name == "maint-tab-config":
            event.stop()
            self.switch_tab("config")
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
