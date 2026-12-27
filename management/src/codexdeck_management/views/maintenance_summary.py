"""Maintenance result summaries, risk explanations and plan metrics."""

from __future__ import annotations

from collections.abc import Mapping

from codexdeck.presentation.tui.theme import state_colors
from rich.text import Text

from .. import maintenance_backend as backend
from ..i18n import MAINT, normalize_lang, op_description, op_label, prune_hint, state_label
from ..sessions import fmt_size
from .maintenance_history_view import HISTORY_TOOLS, RECOVERY_TOOL, history_lines, recovery_lines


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


def status_renderable(
    rows: list[dict],
    lang: str = "zh",
    colors: Mapping[str, str] | None = None,
) -> Text:
    """Rich-styled maintenance result summary matching status_text() content."""
    norm = normalize_lang(lang)
    strings = MAINT[norm]
    palette = colors or state_colors(True)
    text = Text()
    for row_idx, row in enumerate(rows):
        if row_idx:
            text.append("\n")
        state = row["state"]
        has_error = bool(row.get("error"))
        if state == "已完成" and not has_error:
            icon, state_style = "✓ ", f"bold {palette['success']}"
        elif state in {"未执行", "执行中"} and not has_error:
            icon, state_style = "⚠ ", f"bold {palette['warning']}"
        else:
            icon, state_style = "✗ ", f"bold {palette['error']}"
        text.append(icon, style=state_style)
        text.append(op_label(row["op"], norm), style="bold")
        text.append(" · ", style="dim")
        text.append(state_label(state, norm), style=state_style)
        if has_error:
            text.append("\n  ✗ ", style=f"bold {palette['error']}")
            text.append(str(row["error"]), style=palette["error"])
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
                    text.append("\n  ")
                    text.append(f"{label}: ", style="dim")
                    text.append(str(value), style="bold")
            for path in result.get("retained", []):
                text.append("\n  ⚠ ", style=palette["warning"])
                text.append(f"{strings['result_retained']} ", style=palette["warning"])
                text.append(str(path), style="dim")
            if row["op"] == "vacuum":
                for item in result.get("targets", []):
                    if item.get("error"):
                        text.append("\n  ✗ ", style=f"bold {palette['error']}")
                        text.append(f"{item['path']} · {item['error']}", style=palette["error"])
            else:
                for item in result.get("failed", []):
                    tid = item.get("id", strings["session_fallback"])
                    err = item.get("error", strings["failed_fallback"])
                    text.append("\n  ✗ ", style=f"bold {palette['error']}")
                    text.append(f"{tid} · {err}", style=palette["error"])
            if row["op"] in HISTORY_TOOLS:
                for line in history_lines(row["op"], result, norm):
                    text.append(f"\n  {line}", style="dim")
            elif row["op"] == RECOVERY_TOOL:
                for line in recovery_lines(result, norm):
                    text.append(f"\n  {line}", style="dim")
            else:
                for line in _result_homes(result.get("homes", []), strings["checked_ok"]):
                    text.append(f"\n{line}", style="dim")
            remaining = result.get("remaining_candidates")
            if remaining:
                text.append("\n  ⚠ ", style=palette["warning"])
                text.append(
                    f"{strings['remaining_candidates']} {remaining['target_count']}",
                    style=palette["warning"],
                )
            for tid in result.get("remaining_confirmed_targets", []):
                text.append("\n  ⚠ ", style=palette["warning"])
                text.append(
                    f"{strings['remaining_confirmed']} {tid}",
                    style=palette["warning"],
                )
        elif isinstance(result, list):
            for line in _result_homes(result, strings["checked_ok"]):
                text.append(f"\n{line}", style="dim")
    return text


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
