"""In-memory inspection and preview-first direct editing for Codex Home configs.

Live configuration values exist only in memory for interactive inspection and
preview-first editing. Never persist source values, prompt text, or credentials
into state files, task summaries, logs, ``repr()``, or raised error messages.
"""

from __future__ import annotations

import copy
import hashlib
import os
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from pathlib import Path
from typing import TYPE_CHECKING

from .config_field_values import FIELDS
from .config_fields import GROUPS, category, extract, render
from .config_files import commit, read
from .config_merge import EMPTY, digest
from .config_sync import _STATE, _baseline, _encode, _groups, _lock
from .homes import DEFAULT_HOME, home_path, list_homes

if TYPE_CHECKING:
    from .config_sync import Plan

EDITABLE_GROUPS = ("ui", "model", "agents")
_EFFORT_CHOICES = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
_RESUME_CWD_CHOICES = ("current", "session")
_INT_PATTERN = re.compile(r"[+-]?[0-9]+")
_TRUE_WORDS = frozenset({"true", "1", "yes", "on", "是", "开启"})
_FALSE_WORDS = frozenset({"false", "0", "no", "off", "否", "关闭"})
_INT64_MAX = 2**63 - 1
_INT32_MAX = 2**31 - 1


class _UnsetType:
    """Sentinel representing a configuration field absent from a Home."""

    def __repr__(self) -> str:
        return "UNSET"

    def __bool__(self) -> bool:
        return False

    def __copy__(self) -> _UnsetType:
        return self

    def __deepcopy__(self, memo: dict[int, object]) -> _UnsetType:
        return self


UNSET = _UnsetType()


@dataclass(frozen=True)
class FieldSpec:
    """Static metadata describing one whitelisted Codex configuration field."""

    key: str
    group: str
    kind: str
    editable: bool
    sensitive: bool = False
    choices: tuple[str, ...] = ()
    minimum: int | None = None
    maximum: int | None = None
    zh: str = ""
    en: str = ""

    def description(self, lang: str = "zh") -> str:
        return self.en if lang == "en" else self.zh

    def hint(self, lang: str = "zh") -> str:
        if self.kind == "bool":
            return "true / false"
        if self.kind == "enum":
            return ", ".join(self.choices)
        if self.kind == "int":
            if self.minimum is not None and self.maximum is not None and self.maximum <= 1_000_000:
                return f"{self.minimum}..{self.maximum}"
            lower = self.minimum if self.minimum is not None else 1
            return f"integer (>= {lower})" if lang == "en" else f"整数 (>= {lower})"
        if self.kind == "identifier":
            return (
                "identifier (letters, digits, ._+:,-)"
                if lang == "en"
                else "标识符（字母、数字及 ._+:,-）"
            )
        if self.kind == "identifiers":
            return (
                "comma-separated identifiers (empty = [])"
                if lang == "en"
                else "逗号分隔标识符（留空表示空列表）"
            )
        return (
            "read-only; clear or sync across Homes"
            if lang == "en"
            else "只读展示；支持清除或跨 Home 同步"
        )


def _build_field_specs() -> dict[str, FieldSpec]:
    editable_defs: tuple[FieldSpec, ...] = (
        # ui (10)
        FieldSpec(
            "tui.status_line", "ui", "identifiers", True,
            zh="状态栏显示项", en="Status bar items",
        ),
        FieldSpec(
            "tui.status_line_use_colors", "ui", "bool", True,
            zh="状态栏彩色高亮", en="Colorized status bar",
        ),
        FieldSpec(
            "tui.theme", "ui", "identifier", True,
            zh="界面主题名称", en="TUI theme name",
        ),
        FieldSpec(
            "tui.session_picker_view", "ui", "identifier", True,
            zh="会话选择器视图", en="Session picker view",
        ),
        FieldSpec(
            "tui.sidebar_width_percent", "ui", "int", True,
            minimum=1, maximum=100,
            zh="侧边栏宽度占比 (1-100)", en="Sidebar width percent (1-100)",
        ),
        FieldSpec(
            "tui.screen_reader_detection_done", "ui", "bool", True,
            zh="已完成读屏器检测", en="Screen reader detection done",
        ),
        FieldSpec(
            "tui.raw_output_mode", "ui", "bool", True,
            zh="原始输出模式", en="Raw output mode",
        ),
        FieldSpec(
            "tui.vim_mode_default", "ui", "bool", True,
            zh="默认启用 Vim 模式", en="Enable Vim mode by default",
        ),
        FieldSpec(
            "tui.resume_cwd", "ui", "enum", True,
            choices=_RESUME_CWD_CHOICES,
            zh="恢复会话工作目录", en="Working directory on resume",
        ),
        FieldSpec(
            "tui.terminal_title", "ui", "identifiers", True,
            zh="终端标题显示项", en="Terminal title items",
        ),
        # model (7)
        FieldSpec(
            "model", "model", "identifier", True,
            zh="默认主模型", en="Default primary model",
        ),
        FieldSpec(
            "model_context_window", "model", "int", True,
            minimum=1, maximum=_INT64_MAX,
            zh="模型上下文窗口大小", en="Model context window size",
        ),
        FieldSpec(
            "model_auto_compact_token_limit", "model", "int", True,
            minimum=1, maximum=_INT64_MAX,
            zh="自动压缩 Token 上限", en="Auto-compact token limit",
        ),
        FieldSpec(
            "model_reasoning_effort", "model", "enum", True,
            choices=_EFFORT_CHOICES,
            zh="推理强度等级", en="Reasoning effort level",
        ),
        FieldSpec(
            "review_model", "model", "identifier", True,
            zh="代码审查模型", en="Code review model",
        ),
        FieldSpec(
            "service_tier", "model", "identifier", True,
            zh="服务等级", en="Service tier",
        ),
        FieldSpec(
            "features.fast_mode", "model", "bool", True,
            zh="快速模式", en="Fast mode",
        ),
        # agents (5)
        FieldSpec(
            "agents.default_subagent_model", "agents", "identifier", True,
            zh="默认子代理模型", en="Default subagent model",
        ),
        FieldSpec(
            "agents.default_subagent_reasoning_effort", "agents", "enum", True,
            choices=_EFFORT_CHOICES,
            zh="默认子代理推理强度", en="Default subagent reasoning effort",
        ),
        FieldSpec(
            "agents.max_threads", "agents", "int", True,
            minimum=1, maximum=_INT64_MAX,
            zh="最大线程数", en="Max agent threads",
        ),
        FieldSpec(
            "agents.max_concurrent_threads_per_session", "agents", "int", True,
            minimum=1, maximum=_INT64_MAX,
            zh="单会话最大并发线程数", en="Max concurrent threads per session",
        ),
        FieldSpec(
            "agents.max_depth", "agents", "int", True,
            minimum=0, maximum=_INT32_MAX,
            zh="最大代理嵌套深度", en="Max agent nesting depth",
        ),
    )
    by_key: dict[str, FieldSpec] = {spec.key: spec for spec in editable_defs}
    specs: dict[str, FieldSpec] = {}
    for group in GROUPS:
        for key in FIELDS[group]:
            if key in by_key:
                specs[key] = by_key[key]
            elif group == "presets":
                slot = key.rsplit(".", 1)[-1]
                specs[key] = FieldSpec(
                    key, "presets", "preset", False, sensitive=True,
                    zh=f"快捷预设槽 {slot}（默认遮罩）",
                    en=f"Quick preset slot {slot} (masked by default)",
                )
            elif group == "keymap":
                suffix = key.removeprefix("tui.keymap.")
                specs[key] = FieldSpec(
                    key, "keymap", "keymap", False, sensitive=False,
                    zh=f"键位绑定 ({suffix})",
                    en=f"Key binding ({suffix})",
                )
            else:
                raise AssertionError(f"Missing FieldSpec metadata for {key}")
    return specs


FIELD_SPECS: dict[str, FieldSpec] = _build_field_specs()
EDITABLE_FIELDS: tuple[str, ...] = tuple(
    key for group in EDITABLE_GROUPS for key in FIELDS[group]
)
PRESET_SLOTS: tuple[str, ...] = tuple(FIELDS["presets"])


def field_spec(key: str) -> FieldSpec:
    """Return structured metadata for a whitelisted configuration field."""
    if type(key) is not str or key not in FIELD_SPECS:
        raise ValueError("不支持的配置字段")
    return FIELD_SPECS[key]
