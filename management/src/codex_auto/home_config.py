"""Seed independent Homes with portable Codex preferences."""

from __future__ import annotations

import json
import re
import tempfile
import tomllib
from pathlib import Path
from typing import Any

PREFERENCES = {
    "": (
        "model model_context_window model_auto_compact_token_limit model_reasoning_effort "
        "review_model service_tier approvals_reviewer approval_policy sandbox_mode web_search"
    ),
    "agents": "default_subagent_model default_subagent_reasoning_effort max_threads",
    "features": "fast_mode",
    "sandbox_workspace_write": "network_access",
    "tui": (
        "status_line status_line_use_colors theme session_picker_view sidebar_width_percent "
        "screen_reader_detection_done raw_output_mode vim_mode_default resume_cwd terminal_title"
    ),
    "tui.keymap.global": "open_external_editor",
}
# These fields take identifiers, key bindings, booleans, counts or lists of identifiers.
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+:,-]{0,127}")


def _preference(value: Any) -> bool:
    if isinstance(value, (bool, int)):
        return True
    if isinstance(value, str):
        return IDENTIFIER.fullmatch(value) is not None
    return isinstance(value, list) and all(
        isinstance(item, str) and IDENTIFIER.fullmatch(item) is not None for item in value
    )


def read_home_preferences(source: Path) -> dict[str, Any]:
    try:
        with (source / "config.toml").open("rb") as stream:
            config = tomllib.load(stream)
    except FileNotFoundError:
        return {}
    except tomllib.TOMLDecodeError as error:
        raise ValueError("主 Home 的 config.toml 格式无效") from error
    return portable_preferences(config)


def portable_preferences(config: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for section, keys in PREFERENCES.items():
        parts = section.split(".") if section else []
        parent = config
        for part in parts:
            parent = parent.get(part, {}) if isinstance(parent, dict) else {}
        if not isinstance(parent, dict):
            continue
        values = {key: parent[key] for key in keys.split() if _preference(parent.get(key))}
        if values:
            destination = result
            for part in parts:
                destination = destination.setdefault(part, {})
            destination.update(values)
    return result


def _toml_lines(config: dict[str, Any], path: tuple[str, ...] = ()) -> list[str]:
    lines = [
        f"{json.dumps(key, ensure_ascii=False)} = {json.dumps(value, ensure_ascii=False)}"
        for key, value in config.items()
        if not isinstance(value, dict)
    ]
    if path and lines:
        lines[:0] = ["[" + ".".join(json.dumps(part, ensure_ascii=False) for part in path) + "]"]
        lines.append("")
    for key, value in config.items():
        if isinstance(value, dict):
            lines.extend(_toml_lines(value, (*path, key)))
    return lines


def write_home_config(target: Path, config: dict[str, Any]) -> None:
    content = "\n".join(_toml_lines(config)) + "\n"
    if tomllib.loads(content) != config:
        raise ValueError("生成的 Home 配置与预期不一致")
    with tempfile.NamedTemporaryFile(
        dir=target, mode="w", encoding="utf-8", delete=False
    ) as stream:
        staged = Path(stream.name)
        try:
            stream.write(content)
            stream.flush()
            staged.replace(target / "config.toml")
        finally:
            staged.unlink(missing_ok=True)
