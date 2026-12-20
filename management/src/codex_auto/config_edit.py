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
from .config_model_capabilities import validate_persistent
from .config_sync import _STATE, _baseline, _encode, _groups, _lock
from .homes import DEFAULT_HOME, home_path, list_homes

if TYPE_CHECKING:
    from .config_sync import Plan

EDITABLE_GROUPS = ("ui", "model", "agents")
_EFFORT_CHOICES = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "persistent")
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
                    zh=f"快捷预设槽 {slot}（默认隐藏正文）",
                    en=f"Quick preset slot {slot} (body hidden by default)",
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


def _single_line(text: str, *, max_chars: int = 80) -> str:
    collapsed = " ↵ ".join(part.strip() for part in text.replace("\r\n", "\n").splitlines())
    if len(collapsed) <= max_chars:
        return collapsed
    return collapsed[: max_chars - 1] + "…"


def format_value(
    key: str,
    value: object,
    *,
    reveal_presets: bool = False,
    lang: str = "zh",
) -> str:
    """Format a validated in-memory field value for interactive display.

    Preset prompts are masked by default (showing label, UTF-8 byte length, and
    a short SHA-256 prefix) unless ``reveal_presets=True`` is explicitly passed.
    Invalid values or credential patterns raise a sanitized ``ValueError``.
    """
    spec = field_spec(key)
    if value is UNSET or value is None:
        return "(unset)" if lang == "en" else "(未设置)"
    if not FIELDS[spec.group][key](value):
        raise ValueError("配置字段值无效或含敏感内容")
    if spec.kind == "bool":
        return "true" if value else "false"
    if spec.kind == "int":
        return str(value)
    if spec.kind in ("enum", "identifier"):
        assert isinstance(value, str)
        return value
    if spec.kind == "identifiers":
        assert isinstance(value, list)
        if not value:
            return "(empty)" if lang == "en" else "(空列表)"
        return ", ".join(str(item) for item in value)
    if spec.kind == "keymap":
        if isinstance(value, list):
            if not value:
                return "(disabled)" if lang == "en" else "(已禁用)"
            return ", ".join(str(item) for item in value)
        return str(value)
    assert spec.kind == "preset" and isinstance(value, dict)
    prompt = value["input"]
    assert isinstance(prompt, str)
    raw_label = value.get("label")
    label = " ".join(raw_label.split()) if isinstance(raw_label, str) and raw_label.strip() else ""
    if reveal_presets:
        return f"{label}: {prompt}" if label else prompt
    encoded = prompt.encode("utf-8")
    short_hash = hashlib.sha256(encoded).hexdigest()[:8]
    tag = "hidden" if lang == "en" else "正文已隐藏"
    masked = f"[{tag} · {len(encoded)} B · #{short_hash}]"
    return f"{label} · {masked}" if label else masked


def format_editable_input(key: str, value: object) -> str:
    """Format an editable field's current value for prefilling a form input."""
    spec = field_spec(key)
    if not spec.editable or value is UNSET or value is None:
        return ""
    if not FIELDS[spec.group][key](value):
        raise ValueError("配置字段值无效或含敏感内容")
    if spec.kind == "bool":
        return "true" if value else "false"
    if spec.kind == "identifiers":
        assert isinstance(value, list)
        return ", ".join(str(item) for item in value)
    return str(value)


def parse_input(key: str, raw_text: str) -> object:
    """Parse and validate user text into a Python value for an editable field.

    Never echoes ``raw_text`` in raised ``ValueError`` messages.
    """
    spec = field_spec(key)
    if not spec.editable:
        raise ValueError("该配置字段不支持直接表单编辑")
    if type(raw_text) is not str:
        raise ValueError("输入内容无效")
    text = raw_text.strip()
    parsed: object
    if spec.kind == "bool":
        lower = text.lower()
        if lower in _TRUE_WORDS:
            parsed = True
        elif lower in _FALSE_WORDS:
            parsed = False
        else:
            raise ValueError("请输入 true 或 false")
    elif spec.kind == "enum":
        lower = text.lower()
        if lower not in spec.choices:
            raise ValueError(f"可选值仅限: {', '.join(spec.choices)}")
        parsed = lower
    elif spec.kind == "int":
        if not _INT_PATTERN.fullmatch(text):
            raise ValueError("请输入有效整数")
        number = int(text)
        minimum = spec.minimum if spec.minimum is not None else 1
        maximum = spec.maximum if spec.maximum is not None else _INT64_MAX
        if not minimum <= number <= maximum:
            if maximum <= 1_000_000:
                raise ValueError(f"请输入 {minimum} 到 {maximum} 之间的整数")
            raise ValueError(f"请输入不小于 {minimum} 且在允许范围内的整数")
        parsed = number
    elif spec.kind == "identifier":
        if not text:
            raise ValueError("字段值不能为空；如需移除请使用清除操作")
        if not FIELDS[spec.group][key](text):
            raise ValueError("字段值格式无效或含敏感内容")
        parsed = text
    elif spec.kind == "identifiers":
        if not text:
            parsed = []
        else:
            items = [part.strip() for part in text.replace("，", ",").split(",")]
            if any(not item for item in items):
                raise ValueError("列表项不能为空，请使用逗号分隔有效标识符")
            if not FIELDS[spec.group][key](items):
                raise ValueError("列表项格式无效或含敏感内容")
            parsed = items
    else:
        raise ValueError("该配置字段不支持直接表单编辑")
    if not FIELDS[spec.group][key](parsed):
        raise ValueError("配置字段值无效或含敏感内容")
    return parsed


@dataclass(frozen=True)
class FieldRow:
    """Per-field summary across all managed Homes (values stay out of repr)."""

    key: str
    group: str
    kind: str
    editable: bool
    sensitive: bool
    status: str  # "same" | "conflict" | "partial" | "unset"
    present_homes: tuple[str, ...]
    missing_homes: tuple[str, ...]
    distinct_count: int
    values: dict[str, object] = dataclass_field(repr=False)


@dataclass(frozen=True)
class ConfigSnapshot:
    """In-memory snapshot of live whitelisted config values across managed Homes."""

    directory: Path
    groups: tuple[str, ...]
    homes: tuple[str, ...]
    values: dict[str, dict[str, object]] = dataclass_field(repr=False)
    fields: tuple[FieldRow, ...]

    def field_row(self, key: str) -> FieldRow | None:
        for row in self.fields:
            if row.key == key:
                return row
        return None

    def value_for(self, home: str, key: str) -> object:
        home_values = self.values.get(home)
        if home_values is None or key not in home_values:
            return UNSET
        return home_values[key]


@dataclass(frozen=True)
class PlanDelta:
    """Human-readable before/after display delta for one config_sync change."""

    home: str
    field: str
    group: str
    action: str  # "set" | "delete"
    source: str | None
    before_text: str = dataclass_field(repr=False)
    after_text: str = dataclass_field(repr=False)


@dataclass(frozen=True)
class EditPlan:
    """Validated, TOCTOU-guarded direct edit plan (values stay out of repr)."""

    directory: Path
    field: str
    group: str
    targets: tuple[str, ...]
    homes: tuple[str, ...]
    value: object = dataclass_field(repr=False)
    changes: dict[str, tuple[object, object]] = dataclass_field(repr=False)
    baseline_changed: bool
    no_op: bool
    fingerprint: tuple = dataclass_field(repr=False)


def _scan_homes(
    directory: Path,
    groups: Sequence[str],
    *,
    load_baseline: bool,
) -> tuple[
    tuple[str, ...],
    dict[str, str],
    dict[str, dict[str, object]],
    dict[str, Path],
    dict[Path, bytes | None],
    dict,
]:
    selected = _groups(groups)
    if directory.is_symlink():
        raise ValueError("配置同步目录不能是链接")
    identities: dict[str, str] = {}
    values: dict[str, dict[str, object]] = {}
    paths: dict[str, Path] = {}
    before: dict[Path, bytes | None] = {}
    previous: dict = {}
    if load_baseline:
        state = directory / _STATE
        before[state] = read(state)
        previous = _baseline(before[state])
    for name in list_homes():
        home = home_path(name)
        if name == DEFAULT_HOME and (Path.home() / name).is_symlink():
            raise ValueError("主 Home 不能是链接")
        if not home.is_dir():
            continue
        info = home.stat()
        if info.st_uid != os.geteuid():
            raise ValueError("Home 目录不属于当前用户")
        identities[name] = f"{info.st_dev}:{info.st_ino}"
        path = paths[name] = home / "config.toml"
        raw = before[path] = read(path)
        try:
            values[name] = extract(raw or b"", selected)
        except (ValueError, RecursionError, OverflowError):
            raise ValueError(f"{name} 的配置字段无效") from None
    if not values or len(set(identities.values())) != len(values):
        raise ValueError("未找到独立的 Home 目录")
    return selected, identities, values, paths, before, previous


def _build_field_row(key: str, homes: tuple[str, ...], values: dict[str, dict[str, object]]) -> FieldRow:
    spec = field_spec(key)
    row_values: dict[str, object] = {}
    present: list[str] = []
    missing: list[str] = []
    hashes: set[str] = set()
    for home in homes:
        if key in values[home]:
            val = values[home][key]
            row_values[home] = val
            present.append(home)
            hashes.add(digest(val))
        else:
            row_values[home] = UNSET
            missing.append(home)
    distinct = len(hashes)
    if not present:
        status = "unset"
    elif distinct > 1:
        status = "conflict"
    elif missing:
        status = "partial"
    else:
        status = "same"
    return FieldRow(
        key=key,
        group=spec.group,
        kind=spec.kind,
        editable=spec.editable,
        sensitive=spec.sensitive,
        status=status,
        present_homes=tuple(present),
        missing_homes=tuple(missing),
        distinct_count=distinct,
        values=row_values,
    )


def inspect_homes(
    directory: Path,
    groups: Sequence[str] = GROUPS,
    *,
    include_empty_presets: bool = False,
) -> ConfigSnapshot:
    """Read live whitelisted config values across all managed Homes into memory."""
    selected, _, values, _, _, _ = _scan_homes(directory, groups, load_baseline=False)
    homes = tuple(values)
    present_keys = {key for home_data in values.values() for key in home_data}
    rows: list[FieldRow] = []
    for group in selected:
        for key in FIELDS[group]:
            if group in EDITABLE_GROUPS:
                rows.append(_build_field_row(key, homes, values))
            elif group == "presets":
                if include_empty_presets or key in present_keys:
                    rows.append(_build_field_row(key, homes, values))
            elif key in present_keys:
                rows.append(_build_field_row(key, homes, values))
    return ConfigSnapshot(
        directory=directory,
        groups=selected,
        homes=homes,
        values=values,
        fields=tuple(rows),
    )


def field_summary(
    row: FieldRow,
    *,
    reveal_presets: bool = False,
    lang: str = "zh",
) -> str:
    """Render a compact summary string for a field row in the inventory table."""
    if row.status == "unset":
        return "(unset)" if lang == "en" else "(未设置)"
    if row.status == "conflict":
        return f"{row.distinct_count} values" if lang == "en" else f"{row.distinct_count} 个不同值"
    sample = row.values[row.present_homes[0]]
    formatted = _single_line(
        format_value(row.key, sample, reveal_presets=reveal_presets, lang=lang),
        max_chars=60,
    )
    if row.status == "partial":
        total = len(row.present_homes) + len(row.missing_homes)
        return f"{formatted} ({len(row.present_homes)}/{total})"
    return formatted


def conflict_value_preview(
    snapshot: ConfigSnapshot,
    field: str,
    home: str,
    *,
    reveal_presets: bool = False,
    lang: str = "zh",
) -> str:
    """Format one candidate Home's value for a conflict resolution selector."""
    field_spec(field)
    value = snapshot.value_for(home, field)
    if value is UNSET:
        return "Delete" if lang == "en" else "删除"
    return _single_line(
        format_value(field, value, reveal_presets=reveal_presets, lang=lang),
        max_chars=80,
    )


def plan_value_deltas(
    snapshot: ConfigSnapshot,
    plan: Plan,
    *,
    reveal_presets: bool = False,
    lang: str = "zh",
) -> tuple[PlanDelta, ...]:
    """Compute formatted before/after deltas for every change in a sync Plan."""
    deltas: list[PlanDelta] = []
    for home, changes in plan.changes.items():
        for key, new_val in changes.items():
            old_val = snapshot.value_for(home, key)
            before_text = _single_line(
                format_value(key, old_val, reveal_presets=reveal_presets, lang=lang),
                max_chars=80,
            )
            after_text = _single_line(
                format_value(
                    key,
                    UNSET if new_val is None else new_val,
                    reveal_presets=reveal_presets,
                    lang=lang,
                ),
                max_chars=80,
            )
            deltas.append(
                PlanDelta(
                    home=home,
                    field=key,
                    group=category(key),
                    action="delete" if new_val is None else "set",
                    source=plan.sources.get(key),
                    before_text=before_text,
                    after_text=after_text,
                )
            )
    return tuple(deltas)


def edit_plan_deltas(
    plan: EditPlan,
    *,
    reveal_presets: bool = False,
    lang: str = "zh",
) -> tuple[tuple[str, str, str], ...]:
    """Format ``(home, before_text, after_text)`` tuples for an EditPlan."""
    rows: list[tuple[str, str, str]] = []
    for home, (before_val, after_val) in plan.changes.items():
        before_text = _single_line(
            format_value(plan.field, before_val, reveal_presets=reveal_presets, lang=lang),
            max_chars=80,
        )
        after_text = _single_line(
            format_value(plan.field, after_val, reveal_presets=reveal_presets, lang=lang),
            max_chars=80,
        )
        rows.append((home, before_text, after_text))
    return tuple(rows)


def _validate_edit_request(
    key: str, value: object, *, allow_non_editable: bool = False
) -> tuple[FieldSpec, object]:
    spec = field_spec(key)
    if value is None or value is UNSET:
        return spec, UNSET
    if not spec.editable and not allow_non_editable:
        raise ValueError("该配置字段不支持直接编辑，仅支持清除或同步")
    if not FIELDS[spec.group][key](value):
        raise ValueError("配置字段值无效或含敏感内容")
    return spec, copy.deepcopy(value)


def _resolve_targets(
    homes: tuple[str, ...],
    targets: Iterable[str] | None,
) -> tuple[str, ...]:
    if targets is None:
        return homes
    if isinstance(targets, (str, bytes)):
        raise ValueError("请选择有效的受管 Home")
    resolved = tuple(dict.fromkeys(targets))
    valid = set(homes)
    if not resolved or any(type(name) is not str or name not in valid for name in resolved):
        raise ValueError("请选择有效的受管 Home")
    return resolved


def _converged_baseline(
    previous: dict,
    key: str,
    after_values: dict[str, object],
    identities: dict[str, str],
) -> dict:
    updated = previous.copy()
    digests = {name: digest(val) for name, val in after_values.items()}
    unique = set(digests.values())
    if len(unique) != 1:
        return updated
    desired = next(iter(unique))
    if desired != EMPTY:
        updated[key] = {"hash": desired, "homes": identities}
        return updated
    if key not in previous:
        return updated
    old = previous[key]
    old_base = old.get("hash", EMPTY)
    removed = old_base if old_base != EMPTY else old.get("removed")
    if isinstance(removed, str):
        updated[key] = {"hash": EMPTY, "homes": identities, "removed": removed}
    else:
        updated.pop(key, None)
    return updated


def _prepare_edit(
    directory: Path,
    key: str,
    value: object,
    targets: Iterable[str] | None,
    *,
    rechecking: bool = False,
    allow_non_editable: bool = False,
) -> tuple[EditPlan, dict[Path, bytes | None], dict[Path, bytes]]:
    spec, target_val = _validate_edit_request(
        key, value, allow_non_editable=allow_non_editable
    )
    _, identities, values, paths, before, previous = _scan_homes(
        directory, (spec.group,), load_baseline=True
    )
    homes = tuple(values)
    try:
        resolved_targets = _resolve_targets(homes, targets)
    except ValueError:
        if rechecking:
            raise ValueError("Home、配置或同步基线已变更，请重新预览") from None
        raise
    target_set = set(resolved_targets)

    raw_target = None if target_val is UNSET else target_val
    target_digest = digest(raw_target)
    changes: dict[str, tuple[object, object]] = {}
    after_values: dict[str, object] = {}
    after: dict[Path, bytes] = {}

    for name in homes:
        current_val = values[name].get(key, UNSET)
        raw_current = None if current_val is UNSET else current_val
        if name in target_set:
            if digest(raw_current) != target_digest:
                changes[name] = (copy.deepcopy(current_val), copy.deepcopy(target_val))
                path = paths[name]
                try:
                    rendered = render(before[path] or b"", {key: raw_target})
                except (ValueError, RecursionError, OverflowError):
                    raise ValueError(f"{name} 的配置无法安全更新") from None
                validate_persistent(path, rendered, {key: raw_target}, before)
                if before[path] is None or rendered != before[path]:
                    after[path] = rendered
            after_values[name] = raw_target
        else:
            after_values[name] = raw_current

    new_baseline = (
        _converged_baseline(previous, key, after_values, identities) if changes else previous
    )
    baseline_changed = new_baseline != previous
    if baseline_changed:
        after[directory / _STATE] = _encode(fields=new_baseline)

    fingerprint = (
        tuple(identities.items()),
        tuple(
            hashlib.sha256(data).digest() if data is not None else None
            for data in before.values()
        ),
    )
    plan = EditPlan(
        directory=directory,
        field=key,
        group=spec.group,
        targets=resolved_targets,
        homes=homes,
        value=copy.deepcopy(target_val),
        changes=changes,
        baseline_changed=baseline_changed,
        no_op=not changes and not baseline_changed,
        fingerprint=fingerprint,
    )
    return plan, before, after


def preview_edit(
    directory: Path,
    field: str,
    value: object,
    targets: Iterable[str] | None = None,
) -> EditPlan:
    """Build a read-only preview plan to set or clear one field across target Homes."""
    return _prepare_edit(directory, field, value, targets)[0]


def preview_copy_from_home(
    directory: Path,
    field: str,
    source_home: str,
    targets: Iterable[str] | None = None,
) -> EditPlan:
    """Build a preview plan copying one Home's validated field value (including presets/keymap)."""
    spec = field_spec(field)
    _, _, values, _, _, _ = _scan_homes(directory, (spec.group,), load_baseline=False)
    if type(source_home) is not str or source_home not in values:
        raise ValueError("请选择有效的来源 Home")
    source_value = values[source_home].get(field, UNSET)
    return _prepare_edit(
        directory,
        field,
        None if source_value is UNSET else source_value,
        targets,
        allow_non_editable=True,
    )[0]


def apply_edit(plan: EditPlan) -> None:
    """Atomically apply a previewed EditPlan after verifying no files drifted."""
    with _lock(plan.directory):
        fresh, before, after = _prepare_edit(
            plan.directory,
            plan.field,
            None if plan.value is UNSET else plan.value,
            plan.targets,
            rechecking=True,
            allow_non_editable=True,
        )
        if fresh.fingerprint != plan.fingerprint or fresh != plan:
            raise ValueError("Home、配置或同步基线已变更，请重新预览")
        if after:
            commit(before, after)
