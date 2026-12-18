"""Freeze mutable builders at the published snapshot boundary."""

from __future__ import annotations

from dataclasses import fields, is_dataclass, replace
from enum import Enum
from functools import lru_cache
from typing import Any, TypeVar, cast

T = TypeVar("T")


class PublishedGuard:
    """Allow builder mutation until an object enters a published snapshot."""

    __slots__ = ("_codexdeck_published",)

    def __setattr__(self, name: str, value: object) -> None:
        if getattr(self, "_codexdeck_published", False):
            raise TypeError(f"published {type(self).__name__} is immutable")
        object.__setattr__(self, name, value)

    @property
    def is_published(self) -> bool:
        return bool(getattr(self, "_codexdeck_published", False))


class FrozenDict(dict[Any, Any]):
    """A dict-compatible mapping that rejects mutation after publication."""

    def _immutable(self, *_args: object, **_kwargs: object) -> None:
        raise TypeError("published mapping is immutable")

    __setitem__ = _immutable
    __delitem__ = _immutable
    clear = _immutable
    pop = _immutable
    popitem = _immutable  # type: ignore[assignment]
    setdefault = _immutable
    update = _immutable
    __ior__ = _immutable  # type: ignore[assignment]

    def __deepcopy__(self, _memo: dict[int, object]) -> FrozenDict:
        return self


def _frozen_dict(value: dict[object, object]) -> FrozenDict:
    frozen = FrozenDict()
    dict.update(frozen, ((freeze_value(key), freeze_value(item)) for key, item in value.items()))
    return frozen


@lru_cache(maxsize=256)
def _publication_fields(cls: type[Any]) -> tuple[bool, tuple[str, ...]]:
    members = fields(cls)
    names = tuple(item.name for item in members if item.init)
    params = vars(cls).get("__dataclass_params__")
    reusable = bool(params and params.frozen and len(names) == len(members))
    return reusable, names


def freeze_value(value: T) -> T:
    """Structurally clone and freeze a value reachable from a public snapshot."""

    if value is None or type(value) in (str, int, float, bool, bytes):
        return value
    if isinstance(value, Enum):
        return value
    if isinstance(value, PublishedGuard) and value.is_published:
        return value
    if isinstance(value, FrozenDict):
        return value
    if isinstance(value, dict):
        return cast(T, _frozen_dict(value))
    if type(value) is tuple:
        items = cast(tuple[Any, ...], value)
        for index, item in enumerate(items):
            frozen = freeze_value(item)
            if frozen is not item:
                tail = tuple(freeze_value(v) for v in items[index + 1:])
                return cast(T, (*items[:index], frozen, *tail))
        return value
    if isinstance(value, (list, tuple)):
        return cast(T, tuple(freeze_value(item) for item in value))
    if isinstance(value, (set, frozenset)):
        return cast(T, frozenset(freeze_value(item) for item in value))
    if is_dataclass(value) and not isinstance(value, type):
        # A frozen record may still contain a list or a mutable builder.
        # Reuse it only when every field survived recursive publication by identity.
        reusable, names = _publication_fields(type(value))
        updates = {}
        for name in names:
            original = getattr(value, name)
            published = freeze_value(original)
            if published is not original or not reusable:
                updates[name] = published
        if reusable and not updates:
            return value
        cloned = replace(value, **updates)
        if isinstance(cloned, PublishedGuard):
            object.__setattr__(cloned, "_codexdeck_published", True)
        return cast(T, cloned)
    return value
