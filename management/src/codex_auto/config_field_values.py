"""Whitelist and validate the portable Codex configuration values."""

from __future__ import annotations

import re
from collections.abc import Callable
from functools import partial

from .config_keymap import KEYMAP, bindings
from .home_config import IDENTIFIER

_CREDENTIAL = re.compile(
    r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----"
    r"|\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9_]{20,}"
    r"|github_pat_[A-Za-z0-9_]{20,}|xox[baprs]-[A-Za-z0-9-]{12,}|(?:AKIA|ASIA)[A-Z0-9]{16})\b"
    r"|\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\b"
    r"|\b[A-Za-z][A-Za-z0-9+.-]*://[^\s/@:]+:[^\s/@]+@"
    r"|(?i:\bauthorization\s*:\s*(?:bearer|basic)\s+\S+|\bbearer\s+[\w.~+/=-]{16,}"
    r"|\b(?:[\w-]+[_-])?(?:api[_-]?key|token|secret|password|passwd|secret_access_key"
    r"|access_key_id)\b[\s\"']*[:=]\s*[\"']?(?!\$)[\w.+/~-]+)"
)
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff]")
PRESET_FIELDS = {"input", "label"}


def _identifier(value: object) -> bool:
    return type(value) is str and bool(IDENTIFIER.fullmatch(value)) and not _CREDENTIAL.search(value)


def _text(value: object) -> bool:
    return (
        type(value) is str and not _CONTROL_CHARACTERS.search(value)
        and not _CREDENTIAL.search(value)
    )


def _choices(options: str) -> Callable[[object], bool]:
    allowed = frozenset(options.split())
    return lambda value: type(value) is str and value in allowed


def _integer(value: object, *, minimum: int = 1, maximum: int = 2**63 - 1) -> bool:
    return type(value) is int and minimum <= value <= maximum


def _boolean(value: object) -> bool:
    return type(value) is bool


def _identifiers(value: object) -> bool:
    return type(value) is list and all(_identifier(item) for item in value)


def _preset(value: object) -> bool:
    if type(value) is not dict or value.keys() - PRESET_FIELDS:
        return False
    prompt = value.get("input")
    return (
        type(prompt) is str and bool(prompt.strip()) and not prompt.lstrip().startswith("!")
        and _text(prompt) and len(prompt.encode("utf-8")) <= 8000
        and ("label" not in value or _text(value["label"]))
    )


_EFFORT = _choices("none minimal low medium high xhigh max persistent")
FIELDS: dict[str, dict[str, Callable[[object], bool]]] = {
    "ui": {
        "tui.status_line": _identifiers,
        "tui.status_line_use_colors": _boolean,
        "tui.theme": _identifier,
        "tui.session_picker_view": _identifier,
        "tui.sidebar_width_percent": partial(_integer, maximum=100),
        "tui.screen_reader_detection_done": _boolean,
        "tui.raw_output_mode": _boolean,
        "tui.vim_mode_default": _boolean,
        "tui.resume_cwd": _choices("current session"),
        "tui.terminal_title": _identifiers,
    },
    "presets": {f"tui.presets.{digit}": _preset for digit in range(10)},
    "keymap": {
        f"tui.keymap.{context}.{action}": bindings
        for context, actions in KEYMAP.items() for action in actions.split()
    },
    "model": {
        "model": _identifier,
        "model_context_window": _integer,
        "model_auto_compact_token_limit": _integer,
        "model_reasoning_effort": _EFFORT,
        "review_model": _identifier,
        "service_tier": _identifier,
        "features.fast_mode": _boolean,
    },
    "agents": {
        "agents.default_subagent_model": _identifier,
        "agents.default_subagent_reasoning_effort": _EFFORT,
        "agents.max_threads": _integer,
        "agents.max_concurrent_threads_per_session": _integer,
        "agents.max_depth": partial(_integer, minimum=0, maximum=2**31 - 1),
    },
}
