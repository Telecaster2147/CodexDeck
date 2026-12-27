"""Independent preferences for automatic recovery after account rotation."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .cli import edit_settings, load_settings


@dataclass(frozen=True)
class RecoveryPolicy:
    resume_persistent: bool = True
    allow_downgrade: bool = False
    preserve_model: bool = True
    review_children: bool = True


OPTIONS = (
    ("resume_persistent", "Persistent 自动续跑", "Resume Persistent"),
    ("allow_downgrade", "允许非 Persistent 降级续跑", "Allow fallback to non-Persistent"),
    ("preserve_model", "优先保留原模型", "Prefer original model"),
    ("review_children", "复核子代理交接", "Review child handoff"),
)


def _key(name: str) -> str:
    return "CODEX_AUTO_" + name.upper()


def _enabled(settings: dict[str, str], name: str) -> bool:
    value = settings.get(_key(name))
    if value in {"0", "1"}:
        return value == "1"
    return getattr(RecoveryPolicy(), name)


def load_policy(directory: Path | None = None) -> RecoveryPolicy:
    settings = load_settings(directory)
    return RecoveryPolicy(**{name: _enabled(settings, name) for name, _, _ in OPTIONS})


def toggle(directory: Path, name: str) -> bool:
    return _update(directory, name, None)


def set_enabled(directory: Path, name: str, enabled: bool) -> bool:
    """Save the value requested by a checkbox even if another window changed it."""
    return _update(directory, name, enabled)


def _update(directory: Path, name: str, requested: bool | None) -> bool:
    if name not in {option[0] for option in OPTIONS}:
        raise ValueError("无效的恢复策略")
    with edit_settings(directory) as settings:
        enabled = not _enabled(settings, name) if requested is None else requested
        settings[_key(name)] = "1" if enabled else "0"
    return enabled


def rows(directory: Path | None = None, *, en: bool = False) -> tuple[tuple[str, str, str], ...]:
    policy = load_policy(directory)
    return tuple(
        (name, english if en else chinese,
         ("On" if en else "开") if getattr(policy, name) else ("Off" if en else "关"))
        for name, chinese, english in OPTIONS
    )
