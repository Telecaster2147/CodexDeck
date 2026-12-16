"""Shared defaults and paths; runtime data stays outside the repository."""

from __future__ import annotations

import os
from pathlib import Path

from codexdeck.xdg import absolute_env, config_home, state_home

from codexdeck_management import __version__

VERSION = __version__


def auto_directory() -> Path:
    if override := os.environ.get("CODEX_AUTO_DIR"):
        return Path(override).expanduser().resolve()
    legacy = Path.home() / "bin" / ".codex-auto"
    if not (absolute_env("XDG_STATE_HOME") or absolute_env("XDG_CONFIG_HOME")) and legacy.is_dir():
        return legacy.resolve()
    return state_home() / "codex-auto"


def config_directory(directory: Path) -> Path:
    """Explicit standalone directories and existing personal installations stay self-contained."""
    if os.environ.get("CODEX_AUTO_DIR") or directory != state_home() / "codex-auto":
        return directory
    return config_home() / "codex-auto"


AUTO_DIR = auto_directory()
SESSIONS_MODULE = "codexdeck_management.sessions"

NON_INTERACTIVE_SUBCOMMANDS = {
    "exec",
    "e",
    "review",
    "login",
    "logout",
    "mcp",
    "app-server",
    "remote-control",
    "exec-server",
    "queue",
    "completion",
    "features",
    "cloud",
    "debug",
    "apply",
    "sandbox",
    "help",
}

PASSTHROUGH_FLAGS = {"-h", "--help", "-V", "--version", "--remote"}

VALUE_OPTIONS = {
    "-c",
    "--config",
    "--enable",
    "--disable",
    "-i",
    "--image",
    "-m",
    "--model",
    "--local-provider",
    "-p",
    "--profile",
    "-s",
    "--sandbox",
    "-C",
    "--cd",
    "--add-dir",
    "-a",
    "--ask-for-approval",
    "--remote",
    "--remote-auth-token-env",
}

ANSI_TERMINAL_MODES_RESET = (
    "\x1b[?25h\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l\x1b[?2004l\x1b[<u"
)

ANSI_TERMINAL_RESET = "\x1b[?1049l" + ANSI_TERMINAL_MODES_RESET
