"""CodexDeck-owned user preferences stored outside Codex data directories."""

from __future__ import annotations

import json
import tempfile
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path

from .xdg import config_home, private_directory

LANGUAGES = {"zh", "en"}
THEMES = {
    "codexdeck-blue",
    "obsidian-slate",
    "tokyo-night",
    "catppuccin-mocha",
    "nord",
    "gruvbox-dark",
    "textual-dark",
    "textual-light",
    "terminal-ansi",
}


@dataclass(frozen=True)
class CodexDeckPreferences:
    startup_animation: bool = True
    group_sessions: bool = True
    show_hidden_sessions: bool = False
    follow_output: bool = True
    notifications: bool = False
    theme: str = "codexdeck-blue"
    language: str = "zh"


def preferences_path(environment: Mapping[str, str] | None = None) -> Path:
    return config_home(environment) / "codexdeck" / "preferences.json"


def load_preferences(path: Path | None = None) -> CodexDeckPreferences:
    target = path or preferences_path()
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return CodexDeckPreferences()
    if not isinstance(payload, dict):
        return CodexDeckPreferences()
    defaults = CodexDeckPreferences()

    def boolean(name: str, default: bool) -> bool:
        value = payload.get(name)
        return value if isinstance(value, bool) else default

    theme = payload.get("theme")
    language = payload.get("language")
    return CodexDeckPreferences(
        startup_animation=boolean("startup_animation", defaults.startup_animation),
        group_sessions=boolean("group_sessions", defaults.group_sessions),
        show_hidden_sessions=boolean(
            "show_hidden_sessions",
            defaults.show_hidden_sessions,
        ),
        follow_output=boolean("follow_output", defaults.follow_output),
        notifications=boolean("notifications", defaults.notifications),
        theme=theme if theme in THEMES else defaults.theme,
        language=language if language in LANGUAGES else defaults.language,
    )


def save_preferences(
    preferences: CodexDeckPreferences,
    path: Path | None = None,
) -> Path:
    target = path or preferences_path()
    private_directory(target.parent)
    data = json.dumps(asdict(preferences), ensure_ascii=True, indent=2) + "\n"
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as output:
        staged = Path(output.name)
        try:
            output.write(data.encode("utf-8"))
            output.flush()
            staged.replace(target)
        finally:
            staged.unlink(missing_ok=True)
    return target
