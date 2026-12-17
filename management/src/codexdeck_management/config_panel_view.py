"""Bilingual labels and redacted configuration sync summaries."""

from __future__ import annotations

from typing import TYPE_CHECKING

from codexdeck.utils import operator_text
from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Button, Select, Static

from codex_auto.config_fields import GROUPS

from .panel_common import MarkedCheckbox

if TYPE_CHECKING:
    from codex_auto.config_sync import Plan


CONFIG_TITLE = {"zh": "配置同步", "en": "Config Sync"}
CONFIG_SCOPE = {"zh": "所有受管 Home", "en": "All managed Homes"}

_GROUP_LABELS = {
    "ui": ("界面偏好", "UI preferences"),
    "presets": ("预设与提示", "Presets & prompts"),
    "keymap": ("键位", "Key bindings"),
    "model": ("模型", "Model"),
    "agents": ("代理配置", "Agent configuration"),
}

_TEXT = {
    "auto_section": ("启动自动同步 · 仅保存偏好", "On launch · preference only"),
    "auto": ("启动时自动同步", "Auto-sync on launch"),
    "preview": ("预览", "Preview"),
    "apply": ("确认同步", "Confirm sync"),
    "save": ("保存偏好", "Save preferences"),
    "close": ("关闭 (Esc)", "Close (Esc)"),
    "ready": ("选择类别后预览。", "Select categories, then preview."),
    "empty_groups": ("请至少选择一个同步类别。", "Select at least one category."),
    "review": ("请核对同步预览。", "Review the sync preview."),
    "refresh": ("请重新预览。", "Preview again to continue."),
    "working": ("正在处理…", "Working…"),
    "busy": ("已有管理任务，请稍后重试。", "Another management task is running. Retry shortly."),
    "failed": ("操作未完成。请重试，或用下方命令诊断。", "Operation incomplete. Retry or use the CLI below."),
    "saved": ("已保存偏好。", "Preferences saved."),
    "applied": ("已同步本次预览中的可执行项。", "Reviewed changes synced."),
    "unchanged": ("没有设置需要同步。", "No settings to sync."),
    "homes": ("预览覆盖 {count} 个 Home", "Preview covers {count} Homes"),
    "baseline": ("记录同步基线", "Record sync baseline"),
    "update": ("更新", "Update"),
    "delete": ("删除", "Delete"),
    "conflicts": (
        "选定来源后重新预览。未选来源的冲突会跳过。",
        "After choosing a source, preview again. Unresolved fields are skipped.",
    ),
    "source": ("选择来源", "Choose source"),
    "enable": ("启用自动同步", "Enable auto-sync"),
    "expand": ("确认自动同步范围", "Confirm auto-sync scope"),
    "warning": (
        "启动时会在所有受管 Home 之间自动同步所选类别。"
        "如果选了预设，私密提示也可能同步。是否保存？",
        "On launch, the selected categories will sync across all managed Homes. "
        "Selecting Presets can also sync private prompts. Save these preferences?",
    ),
}


def config_text(lang: str, key: str) -> str:
    return _TEXT[key][lang == "en"]


def compose_dialog(lang: str, enabled: bool, groups: tuple[str, ...], available: bool) -> ComposeResult:
    with Vertical(id="config-dialog"):
        yield Static(CONFIG_TITLE[lang], id="config-title")
        with VerticalScroll(id="config-body"):
            yield Static(CONFIG_SCOPE[lang], classes="config-hint")
            for group in GROUPS:
                yield MarkedCheckbox(_GROUP_LABELS[group][lang == "en"], group in groups,
                                     compact=True, id=f"config-group-{group}")
            yield Static(config_text(lang, "auto_section"), id="config-auto-hint", classes="config-hint")
            yield MarkedCheckbox(config_text(lang, "auto"), enabled, compact=True, id="config-auto")
            yield Static("", id="config-summary")
            yield Vertical(id="config-conflicts")
        yield Static(config_text(lang, "ready" if available else "failed"), id="config-status")
        with Horizontal(id="config-actions"):
            yield Button(config_text(lang, "preview"), id="config-preview", variant="primary")
            yield Button(config_text(lang, "apply"), id="config-apply", variant="warning", disabled=True)
            yield Button(config_text(lang, "save"), id="config-save")
            yield Button(config_text(lang, "close"), id="config-close")
        yield Static("codex-a config-sync", classes="config-hint")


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


def conflict_controls(lang: str, index: int, field: str, choices: dict[str, bool], selected: str | None):
    options = [
        (
            Text(operator_text(home) + (f" · {config_text(lang, 'delete')}" if deletion else "")),
            home,
        )
        for home, deletion in choices.items()
    ]
    label_classes = "config-conflict-label resolved" if selected else "config-conflict-label"
    return (
        Static(conflict_label_text(field, selected), id=f"config-conflict-label-{index}", classes=label_classes),
        Select(options, prompt=config_text(lang, "source"), value=selected or Select.NULL,
               compact=True, id=f"config-source-{index}"),
    )
