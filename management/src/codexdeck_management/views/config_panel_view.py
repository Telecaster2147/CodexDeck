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
    "preview": ("批量预览同步", "Preview All Sync"),
    "apply": ("确认批量同步", "Apply All Sync"),
    "save": ("保存自动同步设置", "Save Auto-Sync"),
    "close": ("关闭 (Esc)", "Close (Esc)"),
    "show_unset": ("显示未设置项", "Show unset"),
    "all_unset_note": (
        "当前类别暂无已设置项，已展示可配置项。",
        "No fields set yet; showing available options.",
    ),
    "ready": (
        "↑↓ 或 j/k 选字段 · Tab/Shift+Tab 切焦点 · 空格勾选 · Enter 操作",
        "↑↓ or j/k select field · Tab/Shift+Tab move · Space toggle · Enter activate",
    ),
    "empty_groups": ("请至少选择一个同步类别。", "Select at least one category."),
    "review": ("请核对批量同步预览。PgUp/PgDn 翻页", "Review the batch sync preview. PgUp/PgDn to scroll"),
    "refresh_needed": ("已选定冲突来源，请重新「批量预览同步」。", "Source selected. Run Preview All Sync again."),
    "group_changed": ("类别已变更，请重新「批量预览同步」。", "Categories changed. Preview all sync again."),
    "working": ("正在处理…", "Working…"),
    "busy": ("已有管理任务，请稍后重试。", "Another management task is running. Retry shortly."),
    "failed": ("操作未完成。请重试，或用下方命令诊断。", "Operation incomplete. Retry or use the CLI below."),
    "saved": ("已保存自动同步设置。", "Auto-sync settings saved."),
    "applied": ("已同步本次批量预览中的可执行项。", "Reviewed batch changes synced."),
    "edit_preview_ready": (
        "PgUp/PgDn 核对单字段变更，Tab 选「确认写入」。",
        "Review single-field diff with PgUp/PgDn. Tab to Apply Edit.",
    ),
    "edit_noop": ("目标 Home 均已为该值，无需写入。", "Target Homes already match; nothing to write."),
    "edit_applied": ("单字段修改已写入并更新同步基线。", "Config updated and sync baseline refreshed."),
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
    "more_conflicts": ("余 {count} 项", "{count} more"),
    "next_conflict": ("下一冲突", "Next Conflict"),
    "source": ("选择来源 (Home · 值)", "Choose source (Home · value)"),
    "conflict_title": ("冲突来源选择", "Conflict Resolution"),
    "sync_source_title": ("从来源 Home 同步此项", "Sync From Source Home"),
    "sync_field_btn": ("预览同步此项", "Preview Sync Field"),
    "enable": ("启用自动同步", "Enable auto-sync"),
    "expand": ("确认自动同步范围", "Confirm auto-sync scope"),
    "warning": (
        "启动时会在所有受管 Home 之间自动同步所选类别。"
        "如果选了预设，私密提示也可能同步。是否保存？",
        "On launch, the selected categories will sync across all managed Homes. "
        "Selecting Presets can also sync private prompts. Save these settings?",
    ),
    "list_title": ("配置项 ({count})", "Fields ({count})"),
    "col_field": ("配置项", "Field"),
    "col_status": ("状态", "Status"),
    "col_value": ("当前值", "Value"),
    "homes_title": ("各 Home 当前值", "Per-Home Values"),
    "reveal_preset": ("查看正文", "Show body"),
    "hide_preset": ("隐藏正文", "Hide body"),
    "edit_title": ("单字段变更预览", "Single-Field Change"),
    "edit_title_sync_only": ("单字段同步与清除", "Single-Field Sync & Clear"),
    "edit_target_label": ("目标", "Target"),
    "all_managed_homes": ("全部受管 Home", "All managed Homes"),
    "edit_preview_btn": ("预览修改", "Preview Edit"),
    "edit_apply_btn": ("确认写入", "Apply Edit"),
    "edit_clear_btn": ("清除该项", "Clear"),
    "edit_select_prompt": ("选择值", "Choose value"),
    "edit_input_placeholder": ("输入新值…", "Enter value…"),
    "sync_preview_title": ("批量同步变更预览", "Batch Sync Preview"),
    "sync_preview_empty": ("选择顶部「批量预览同步」查看跨 Home 变更与冲突。", "Choose Preview All Sync above to inspect cross-Home changes."),
    "no_field_selected": ("未选中配置项。", "No field selected."),
    "no_homes": ("未检测到受管 Home。", "No managed Homes detected."),
    "cli_hint": ("CLI: codex-a config-sync", "CLI: codex-a config-sync"),
    "edit_invalid": ("输入值无效，请按提示格式填写。", "Invalid value; check the expected format."),
    "edit_clear_noop": ("目标 Home 均未设置该项。", "Field is already unset in target Homes."),
    "persistent_unknown": (
        "Persistent 模型能力无法确认（自定义模型提供方或目录）。",
        "Persistent model capability unknown (custom provider or catalog).",
    ),
    "persistent_unverified": (
        "目标模型的 Persistent 能力未获确认，请先更新模型缓存或检查目标模型。",
        "Persistent model support is unverified for a target Home; refresh its model cache or check the model.",
    ),
    "persistent_hidden_note": (
        "部分目标模型未确认支持 persistent",
        "persistent unverified for target model",
    ),
}


def field_display_name(row: FieldRow, lang: str) -> str:
    """Return a concise human-readable field label for the left table."""
    spec = config_edit.field_spec(row.key)
    if row.group == "presets":
        slot = row.key.rsplit(".", 1)[-1]
        return f"Preset {slot}" if lang == "en" else f"快捷预设 {slot}"
    if row.group == "keymap":
        suffix = row.key.removeprefix("tui.keymap.")
        return f"Keymap: {suffix}" if lang == "en" else f"键位: {suffix}"
    return spec.description(lang) or row.key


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
    desc = spec.description(lang)
    if desc:
        header.append(operator_text(desc), style="bold")
        header.append(f"  [{group_tag(row.group, lang)}]", style=palette["info"])
        header.append(f"\n{operator_text(row.key)}", style="dim")
    else:
        header.append(operator_text(row.key), style="bold")
        header.append(f"  [{group_tag(row.group, lang)}]", style=palette["info"])
    return header


def per_home_values_text(
    snapshot: ConfigSnapshot,
    row: FieldRow,
    *,
    reveal_preset: bool,
    selected_source: str | None,
    lang: str,
    colors: Mapping[str, str] | None = None,
) -> Text:
    palette = colors or state_colors(True)
    text = Text()
    for idx, home in enumerate(snapshot.homes):
        if idx:
            text.append("\n")
        value = snapshot.value_for(home, row.key)
        is_source = selected_source == home
        prefix = "★ " if is_source else "• "
        text.append(prefix, style=f"bold {palette['success']}" if is_source else "dim")
        text.append(operator_text(home), style="bold" if is_source else "")
        text.append(": ")
        if value is config_edit.UNSET:
            unset_label = config_edit.format_value(row.key, value, lang=lang)
            text.append(unset_label, style="dim")
        else:
            formatted = config_edit.format_value(
                row.key,
                value,
                reveal_presets=reveal_preset and row.sensitive,
                lang=lang,
            )
            style = palette["warning"] if (row.sensitive and not reveal_preset) else ""
            text.append(_safe_multiline(formatted), style=style)
    return text


def conflict_label_text(field: str, selected: str | None) -> Text:
    label = Text()
    if selected:
        label.append("✓ ", style="bold")
    label.append(operator_text(field))
    if selected:
        label.append(f" ← {operator_text(selected)}")
    return label


def conflict_options(
    snapshot: ConfigSnapshot | None,
    field: str,
    candidate_homes: Sequence[str],
    *,
    deletions: Sequence[str] = (),
    reveal_preset: bool = False,
    lang: str = "zh",
) -> list[tuple[Text, str]]:
    deleted_set = set(deletions)
    options: list[tuple[Text, str]] = []
    for home in candidate_homes:
        if snapshot is not None:
            preview = config_edit.conflict_value_preview(
                snapshot,
                field,
                home,
                reveal_presets=reveal_preset,
                lang=lang,
            )
            label = f"{operator_text(home)} · {operator_text(preview, max_cells=64)}"
        else:
            suffix = f" · {config_text(lang, 'delete')}" if home in deleted_set else ""
            label = f"{operator_text(home)}{suffix}"
        options.append((Text(label), home))
    return options


def edit_preview_text(
    plan: EditPlan,
    *,
    reveal_preset: bool = False,
    lang: str = "zh",
    colors: Mapping[str, str] | None = None,
) -> Text:
    palette = colors or state_colors(True)
    if plan.no_op:
        key = "edit_clear_noop" if plan.value is config_edit.UNSET else "edit_noop"
        return Text(config_text(lang, key), style="dim")
    deltas = config_edit.edit_plan_deltas(plan, reveal_presets=reveal_preset, lang=lang)
    text = Text()
    for idx, (home, before_text, after_text) in enumerate(deltas):
        if idx:
            text.append("\n")
        text.append(f"• {operator_text(home)}: ", style="bold")
        text.append(operator_text(before_text, max_cells=48), style="dim")
        text.append(" → ", style=palette["warning"])
        text.append(operator_text(after_text, max_cells=48), style=f"bold {palette['success']}")
    if plan.baseline_changed:
        if deltas:
            text.append("\n")
        text.append(f"• {config_text(lang, 'baseline')}", style=palette["info"])
    return text


def sync_preview_text(
    snapshot: ConfigSnapshot | None,
    plan: Plan,
    *,
    revealed_field: str | None = None,
    lang: str = "zh",
    colors: Mapping[str, str] | None = None,
) -> Text:
    palette = colors or state_colors(True)
    text = Text()
    text.append(config_text(lang, "homes").format(count=len(plan.homes)), style="bold")

    has_changes = False
    if snapshot is not None:
        deltas = config_edit.plan_value_deltas(snapshot, plan, reveal_presets=False, lang=lang)
        for delta in deltas:
            has_changes = True
            before_str = delta.before_text
            after_str = delta.after_text
            if revealed_field and delta.field == revealed_field:
                old_val = snapshot.value_for(delta.home, delta.field)
                new_raw = plan.changes.get(delta.home, {}).get(delta.field)
                before_str = config_edit.format_value(
                    delta.field, old_val, reveal_presets=True, lang=lang
                )
                after_str = config_edit.format_value(
                    delta.field,
                    config_edit.UNSET if new_raw is None else new_raw,
                    reveal_presets=True,
                    lang=lang,
                )
            text.append("\n  ")
            text.append(f"{operator_text(delta.home)}: ", style="bold")
            text.append(operator_text(delta.field), style=palette["info"])
            text.append(" (")
            text.append(operator_text(before_str, max_cells=40), style="dim")
            text.append(" → ", style=palette["warning"])
            text.append(operator_text(after_str, max_cells=40), style=palette["success"])
            text.append(")")
            if delta.source:
                text.append(f" ← {operator_text(delta.source)}", style="dim")
    else:
        for home, changes in plan.changes.items():
            if not changes:
                continue
            has_changes = True
            text.append(f"\n{operator_text(home)}", style="bold")
            for field, value in changes.items():
                action = config_text(lang, "delete" if value is None else "update")
                source = plan.sources.get(field)
                suffix = f" ← {operator_text(source)}" if source else ""
                text.append(f"\n  {action} · {operator_text(field)}{suffix}")

    if plan.baseline_changed:
        text.append(f"\n• {config_text(lang, 'baseline')}", style=palette["info"])

    if plan.conflicts:
        names = ", ".join(operator_text(name) for name in plan.conflicts)
        text.append(
            "\n" + config_text(lang, "conflicts_list").format(count=len(plan.conflicts), fields=names),
            style=f"bold {palette['warning']}",
        )
        text.append("\n" + config_text(lang, "conflicts_hint"), style="dim")
    elif not has_changes and not plan.baseline_changed:
        text.append("\n" + config_text(lang, "unchanged"), style="dim")
    return text


def plan_summary(lang: str, plan: Plan) -> Text:
    """Backward-compatible redacted summary helper."""
    return sync_preview_text(None, plan, lang=lang)
