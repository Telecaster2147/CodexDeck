"""Bilingual labels, live inspection renderers, and preview helpers for F4 Shared Config."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING

from codexdeck.presentation.tui.theme import state_colors
from codexdeck.utils import operator_text
from rich.text import Text

from codex_auto import config_edit

if TYPE_CHECKING:
    from codex_auto.config_edit import ConfigSnapshot, EditPlan, FieldRow
    from codex_auto.config_sync import Plan


CONFIG_TITLE = {"zh": "共享配置", "en": "Shared Config"}
CONFIG_SCOPE = {"zh": "所有受管 Home", "en": "All managed Homes"}

GROUP_LABELS: dict[str, tuple[str, str]] = {
    "ui": ("界面偏好", "UI preferences"),
    "presets": ("预设与提示", "Presets & prompts"),
    "keymap": ("键位", "Key bindings"),
    "model": ("模型", "Model"),
    "agents": ("代理配置", "Agent configuration"),
}

GROUP_TAGS: dict[str, tuple[str, str]] = {
    "ui": ("界面", "UI"),
    "presets": ("预设", "Preset"),
    "keymap": ("键位", "Keymap"),
    "model": ("模型", "Model"),
    "agents": ("代理", "Agent"),
}

_STATUS_LABELS: dict[str, tuple[str, str]] = {
    "same": ("一致", "Same"),
    "conflict": ("冲突", "Conflict"),
    "conflict_resolved": ("冲突✓", "Conflict✓"),
    "partial": ("部分", "Partial"),
    "unset": ("未设", "Unset"),
}

_TEXT: dict[str, tuple[str, str]] = {
    "auto": ("启动时自动同步", "Auto-sync on launch"),
    "refresh": ("刷新", "Refresh"),
    "preview": ("预览同步", "Preview Sync"),
    "apply": ("确认同步", "Confirm Sync"),
    "save": ("保存偏好", "Save Prefs"),
    "close": ("关闭 (Esc)", "Close (Esc)"),
    "ready": ("选择配置项查看各 Home 值、直接编辑或预览同步。", "Select a field to inspect, edit, or preview sync."),
    "empty_groups": ("请至少选择一个同步类别。", "Select at least one category."),
    "review": ("请核对同步预览。", "Review the sync preview."),
    "refresh_needed": ("已选定冲突来源，请重新预览同步。", "Source selected. Click Preview Sync to review."),
    "group_changed": ("类别已变更，请重新预览同步。", "Categories changed. Preview sync again."),
    "working": ("正在处理…", "Working…"),
    "busy": ("已有管理任务，请稍后重试。", "Another management task is running. Retry shortly."),
    "failed": ("操作未完成。请重试，或用下方命令诊断。", "Operation incomplete. Retry or use the CLI below."),
    "saved": ("已保存偏好。", "Preferences saved."),
    "applied": ("已同步本次预览中的可执行项。", "Reviewed changes synced."),
    "edit_preview_ready": ("请核对修改预览后点击「确认写入」。", "Review edit diff, then click Apply Edit."),
    "edit_noop": ("目标 Home 均已为该值，无需写入。", "Target Homes already match; nothing to write."),
    "edit_applied": ("配置修改已写入并更新同步基线。", "Config updated and sync baseline refreshed."),
    "edit_stale": ("输入或目标已变更，请重新预览修改。", "Target or input changed. Preview edit again."),
    "unchanged": ("没有设置需要同步。", "No settings to sync."),
    "homes": ("预览覆盖 {count} 个 Home", "Preview covers {count} Homes"),
    "baseline": ("将更新同步基线", "Will update sync baseline"),
    "update": ("更新", "Update"),
    "delete": ("删除", "Delete"),
    "conflicts_hint": (
        "选定来源后重新预览。未选来源的冲突会跳过。",
        "After choosing a source, preview again. Unresolved fields are skipped.",
    ),
    "conflicts_list": ("未解决冲突 ({count}): {fields}", "Unresolved conflicts ({count}): {fields}"),
    "more_conflicts": ("另有 {count} 项冲突待选来源", "{count} more conflict(s) pending"),
    "next_conflict": ("下一冲突", "Next Conflict"),
    "source": ("选择来源 (Home · 值)", "Choose source (Home · value)"),
    "conflict_title": ("冲突来源选择", "Conflict Resolution"),
    "enable": ("启用自动同步", "Enable auto-sync"),
    "expand": ("确认自动同步范围", "Confirm auto-sync scope"),
    "warning": (
        "启动时会在所有受管 Home 之间自动同步所选类别。"
        "如果选了预设，私密提示也可能同步。是否保存？",
        "On launch, the selected categories will sync across all managed Homes. "
        "Selecting Presets can also sync private prompts. Save these preferences?",
    ),
    "list_title": ("配置项 ({count})", "Fields ({count})"),
    "col_field": ("配置项", "Field"),
    "col_status": ("状态", "Status"),
    "col_value": ("当前值", "Value"),
    "homes_title": ("各 Home 当前值", "Per-Home Values"),
    "reveal_preset": ("查看预设内容", "Reveal preset"),
    "hide_preset": ("隐藏预设内容", "Hide preset"),
    "edit_title": ("直接编辑", "Direct Edit"),
    "edit_target_label": ("目标", "Target"),
    "all_managed_homes": ("全部受管 Home", "All managed Homes"),
    "edit_preview_btn": ("预览修改", "Preview Edit"),
    "edit_apply_btn": ("确认写入", "Apply Edit"),
    "edit_clear_btn": ("清除该项", "Clear"),
    "edit_select_prompt": ("选择值", "Choose value"),
    "sync_preview_title": ("同步变更预览", "Sync Preview"),
    "sync_preview_empty": ("点击「预览同步」查看跨 Home 变更与冲突。", "Click Preview Sync to inspect cross-Home changes."),
    "no_field_selected": ("未选中配置项。", "No field selected."),
    "no_homes": ("未检测到受管 Home。", "No managed Homes detected."),
    "cli_hint": ("CLI: codex-a config-sync", "CLI: codex-a config-sync"),
    "edit_invalid": ("输入值无效，请按提示格式填写。", "Invalid value; check the expected format."),
    "edit_clear_noop": ("目标 Home 均未设置该项。", "Field is already unset in target Homes."),
}


def config_text(lang: str, key: str) -> str:
    return _TEXT[key][lang == "en"]


def group_label(group: str, lang: str) -> str:
    return GROUP_LABELS[group][lang == "en"]


def group_tag(group: str, lang: str) -> str:
    return GROUP_TAGS[group][lang == "en"]


def _safe_multiline(raw: str) -> str:
    return "\n".join(operator_text(line, max_cells=240) for line in raw.replace("\r\n", "\n").splitlines())


def status_badge(
    status: str,
    *,
    resolved: bool = False,
    lang: str = "zh",
    colors: Mapping[str, str] | None = None,
) -> Text:
    palette = colors or state_colors(True)
    key = "conflict_resolved" if status == "conflict" and resolved else status
    label = _STATUS_LABELS.get(key, (status, status))[lang == "en"]
    if key == "conflict":
        style = f"bold {palette['error']}"
    elif key == "conflict_resolved":
        style = f"bold {palette['success']}"
    elif key == "partial":
        style = palette["warning"]
    elif key == "same":
        style = palette["success"]
    else:
        style = "dim"
    return Text(label, style=style)


def field_header_text(
    row: FieldRow,
    lang: str,
    colors: Mapping[str, str] | None = None,
) -> Text:
    palette = colors or state_colors(True)
    spec = config_edit.field_spec(row.key)
    header = Text()
    header.append(operator_text(row.key), style="bold")
    header.append(f"  [{group_tag(row.group, lang)}]", style=palette["info"])
    desc = spec.description(lang)
    if desc:
        header.append(f"\n{operator_text(desc)}", style="dim")
    return header



def plan_summary(lang: str, plan: Plan) -> Text:
    lines = [config_text(lang, "homes").format(count=len(plan.homes))]
    for home, changes in plan.changes.items():
        if not changes:
            continue
        lines.append(operator_text(home))
        for field, value in changes.items():
            action = config_text(lang, "delete" if value is None else "update")
            source = plan.sources.get(field)
            suffix = f" ← {operator_text(source)}" if source else ""
            lines.append(f"  {action} · {operator_text(field)}{suffix}")
    if plan.baseline_changed:
        lines.append(config_text(lang, "baseline"))
    if plan.conflicts:
        lines.append(config_text(lang, "conflicts"))
    elif len(lines) == 1:
        lines.append(config_text(lang, "unchanged"))
    return Text("\n".join(lines))


def conflict_label_text(field: str, selected: str | None) -> Text:
    label = Text()
    if selected:
        label.append("✓ ", style="bold")
    label.append(operator_text(field))
    return label
