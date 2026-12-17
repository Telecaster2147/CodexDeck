"""Read and patch the portable fields in a Codex Home's TOML document."""

from __future__ import annotations

import tomllib
from collections.abc import MutableMapping

import tomlkit
from tomlkit.exceptions import TOMLKitError
from tomlkit.items import AoT, Comment, InlineTable, Table

from .config_field_values import FIELDS, PRESET_FIELDS

GROUPS = ("ui", "presets", "keymap", "model", "agents")
DEFAULT_GROUPS = GROUPS[:3]

_ABSENT = object()
_CATEGORY = {key: group for group, fields in FIELDS.items() for key in fields}


def category(key: str) -> str:
    """Return the group of a supported field path."""
    if type(key) is not str or key not in _CATEGORY:
        raise ValueError("不支持的配置字段")
    return _CATEGORY[key]


def _parse(raw: bytes) -> dict[str, object]:
    try:
        return tomllib.loads(raw.decode("utf-8"))
    except (AttributeError, ValueError, RecursionError):
        raise ValueError("config.toml 格式无效") from None


def _parent(document: MutableMapping, path: list[str], *, create: bool) -> MutableMapping | None:
    for part in path:
        if part not in document:
            if not create:
                return None
            if isinstance(document, InlineTable) or (
                isinstance(document, Table) and document.is_super_table()
            ):
                document[part] = tomlkit.inline_table()
            else:
                document[part] = tomlkit.table()
        document = document[part]
        if not isinstance(document, MutableMapping):
            raise ValueError("配置字段所在位置需要 TOML 表")
    return document


def extract(raw: bytes, groups: tuple[str, ...]) -> dict[str, object]:
    """Read selected portable values without retaining source formatting or comments."""
    if any(type(group) is not str or group not in FIELDS for group in groups):
        raise ValueError("不支持的配置类别")
    document = _parse(raw)
    result = {}
    for group in dict.fromkeys(groups):
        for key, valid in FIELDS[group].items():
            *path, name = key.split(".")
            parent = _parent(document, path, create=False)
            if parent is not None and name in parent:
                value = parent[name]
                if not valid(value):
                    raise ValueError("配置字段值无效或含敏感内容")
                result[key] = value
    return result


def _edit_slot(
    document: tomlkit.TOMLDocument, parent: MutableMapping, name: str, value: object
) -> None:
    slot = parent.get(name, _ABSENT)
    if slot is not _ABSENT and (
        not isinstance(slot, MutableMapping) or slot.keys() - PRESET_FIELDS
    ):
        raise ValueError("现有预设槽含有不支持的内容")
    if value is None:
        if isinstance(slot, Table):
            # TOMLKit attaches following standalone comments to the preceding table.
            for _, item in slot.value.body:
                if isinstance(item, Comment):
                    document.add(item)
        parent.pop(name, None)
        return
    assert isinstance(value, dict)
    slot = _parent(parent, [name], create=True)
    assert slot is not None
    for field in ("input", "label"):
        if field in value:
            if slot.get(field) != value[field]:
                slot[field] = value[field]
        else:
            slot.pop(field, None)


def _values(document: dict, path: tuple[str, ...] = ()) -> dict[tuple[str, ...], str]:
    values = {}
    for name, value in document.items():
        key = (*path, name)
        if isinstance(value, dict):
            values.update(_values(value, key))
        else:
            values[key] = repr(value)
    return values


def render(raw: bytes, changes: dict[str, object]) -> bytes:
    """Apply selected changes to the destination without copying source comments."""
    for key, value in changes.items():
        group = category(key)
        if value is not None and not FIELDS[group][key](value):
            raise ValueError("配置字段值无效或含敏感内容")
    original = _parse(raw)
    try:
        expected = _values(original)
        document = tomlkit.parse(raw.decode("utf-8"))
        for key, value in changes.items():
            *path, name = key.split(".")
            parent = _parent(document, path, create=value is not None)
            if parent is None:
                continue
            if category(key) == "presets":
                _edit_slot(document, parent, name, value)
                for field in PRESET_FIELDS:
                    expected.pop((*path, name, field), None)
            else:
                current = parent.get(name)
                if isinstance(current, (MutableMapping, AoT)):
                    raise ValueError("配置字段位置已有不支持的 TOML 表")
                expected.pop((*path, name), None)
                if value is None:
                    parent.pop(name, None)
                elif repr(current) != repr(value):
                    parent[name] = value
            if value is not None:
                expected.update(_values({name: value}, tuple(path)))
        rendered = tomlkit.dumps(document).encode("utf-8")
        actual = _values(_parse(rendered))
    except (TOMLKitError, RecursionError, TypeError, UnicodeError):
        raise ValueError("无法更新 config.toml") from None
    if actual != expected:
        raise ValueError("配置写入结果与预期不一致")
    return rendered
