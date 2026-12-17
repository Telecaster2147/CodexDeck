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
