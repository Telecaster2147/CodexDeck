"""Shared semantic colors, calm curated themes, and terminal color helpers."""

from __future__ import annotations

import os
from collections.abc import Mapping, MutableMapping

from textual.theme import Theme

CODEXDECK_BLUE_THEME = Theme(
    name="codexdeck-blue",
    primary="#60a5fa",
    secondary="#93c5fd",
    warning="#eab308",
    error="#f87171",
    success="#4ade80",
    accent="#60a5fa",
    foreground="#e2e8f0",
    background="#0b1120",
    surface="#111a2e",
    panel="#1b2740",
    boost="#243352",
    dark=True,
    variables={
        "border": "#263554",
        "border-blurred": "#1c2841",
        "text": "#e2e8f0",
        "text-muted": "#7c8fa8",
        "foreground-muted": "#7c8fa8",
        "block-cursor-background": "#60a5fa",
        "block-cursor-foreground": "#0b1120",
        "button-color-foreground": "#0b1120",
        "footer-key-foreground": "#60a5fa",
    },
)

OBSIDIAN_SLATE_THEME = Theme(
    name="obsidian-slate",
    primary="#58a6ff",
    secondary="#79c0ff",
    warning="#d29922",
    error="#f85149",
    success="#3fb950",
    accent="#58a6ff",
    foreground="#e6edf3",
    background="#0d1117",
    surface="#161b22",
    panel="#21262d",
    boost="#2b3139",
    dark=True,
    variables={
        "border": "#30363d",
        "border-blurred": "#21262d",
        "text": "#e6edf3",
        "text-muted": "#8b949e",
        "foreground-muted": "#8b949e",
        "block-cursor-background": "#58a6ff",
        "block-cursor-foreground": "#0d1117",
        "button-color-foreground": "#0d1117",
        "footer-key-foreground": "#58a6ff",
    },
)

TOKYO_NIGHT_THEME = Theme(
    name="tokyo-night",
    primary="#7aa2f7",
    secondary="#89ddff",
    warning="#e0af68",
    error="#f7768e",
    success="#9ece6a",
    accent="#7dcfff",
    foreground="#c0caf5",
    background="#16161e",
    surface="#1a1b26",
    panel="#24283b",
    boost="#2f3549",
    dark=True,
    variables={
        "border": "#2f3549",
        "border-blurred": "#24283b",
        "text": "#c0caf5",
        "text-muted": "#787c99",
        "foreground-muted": "#787c99",
        "block-cursor-background": "#7aa2f7",
        "block-cursor-foreground": "#16161e",
        "button-color-foreground": "#16161e",
        "footer-key-foreground": "#7aa2f7",
    },
)

CATPPUCCIN_MOCHA_THEME = Theme(
    name="catppuccin-mocha",
    primary="#89b4fa",
    secondary="#b4befe",
    warning="#f9e2af",
    error="#f38ba8",
    success="#a6e3a1",
    accent="#89b4fa",
    foreground="#cdd6f4",
    background="#11111b",
    surface="#181825",
    panel="#262738",
    boost="#313244",
    dark=True,
    variables={
        "border": "#313244",
        "border-blurred": "#262738",
        "text": "#cdd6f4",
        "text-muted": "#9399b2",
        "foreground-muted": "#9399b2",
        "input-cursor-foreground": "#11111b",
        "input-cursor-background": "#cdd6f4",
        "input-selection-background": "#45475a",
        "block-cursor-background": "#89b4fa",
        "block-cursor-foreground": "#11111b",
        "button-color-foreground": "#11111b",
        "footer-key-foreground": "#89b4fa",
    },
)

NORD_THEME = Theme(
    name="nord",
    primary="#88c0d0",
    secondary="#81a1c1",
    warning="#ebcb8b",
    error="#bf616a",
    success="#a3be8c",
    accent="#8fbcbb",
    foreground="#eceff4",
    background="#2e3440",
    surface="#3b4252",
    panel="#434c5e",
    boost="#4c566a",
    dark=True,
    variables={
        "border": "#434c5e",
        "border-blurred": "#3b4252",
        "text": "#eceff4",
        "text-muted": "#9aa8be",
        "foreground-muted": "#9aa8be",
        "input-selection-background": "#81a1c1 35%",
        "block-cursor-background": "#88c0d0",
        "block-cursor-foreground": "#2e3440",
        "button-color-foreground": "#2e3440",
        "footer-key-foreground": "#88c0d0",
    },
)

GRUVBOX_DARK_THEME = Theme(
    name="gruvbox-dark",
    primary="#83a598",
    secondary="#8ec07c",
    warning="#fabd2f",
    error="#fb4934",
    success="#b8bb26",
    accent="#83a598",
    foreground="#ebdbb2",
    background="#282828",
    surface="#3c3836",
    panel="#504945",
    boost="#665c54",
    dark=True,
    variables={
        "border": "#504945",
        "border-blurred": "#3c3836",
        "text": "#ebdbb2",
        "text-muted": "#a89984",
        "foreground-muted": "#a89984",
        "input-selection-background": "#689d6a 40%",
        "block-cursor-background": "#83a598",
        "block-cursor-foreground": "#282828",
        "button-color-foreground": "#282828",
        "footer-key-foreground": "#83a598",
    },
)

TEXTUAL_DARK_THEME = Theme(
    name="textual-dark",
    primary="#4ea1f3",
    secondary="#7ab8f5",
    warning="#e0a538",
    error="#e5536b",
    success="#4ebf71",
    accent="#4ea1f3",
    foreground="#e4e4e7",
    background="#121215",
    surface="#1a1a1f",
    panel="#25252b",
    boost="#303038",
    dark=True,
    variables={
        "border": "#32323a",
        "border-blurred": "#25252b",
        "text": "#e4e4e7",
        "text-muted": "#8e8e9a",
        "foreground-muted": "#8e8e9a",
        "block-cursor-background": "#4ea1f3",
        "block-cursor-foreground": "#121215",
        "button-color-foreground": "#121215",
        "footer-key-foreground": "#4ea1f3",
    },
)

TEXTUAL_LIGHT_THEME = Theme(
    name="textual-light",
    primary="#0969da",
    secondary="#218bff",
    warning="#9a6700",
    error="#cf222e",
    success="#1a7f37",
    accent="#0969da",
    foreground="#1f2328",
    background="#f6f8fa",
    surface="#ffffff",
    panel="#eaeef2",
    boost="#dde3ea",
    dark=False,
    variables={
        "border": "#d0d7de",
        "border-blurred": "#e2e7ec",
        "text": "#1f2328",
        "text-muted": "#59636e",
        "foreground-muted": "#59636e",
        "text-primary": "#0969da",
        "text-secondary": "#0550ae",
        "text-warning": "#9a6700",
        "text-error": "#cf222e",
        "text-success": "#1a7f37",
        "text-accent": "#0969da",
        "primary-muted": "#ddf4ff",
        "block-cursor-background": "#0969da",
        "block-cursor-foreground": "#ffffff",
        "button-color-foreground": "#ffffff",
        "button-foreground": "#1f2328",
        "footer-key-foreground": "#0969da",
    },
)

TERMINAL_ANSI_THEME = Theme(
    name="terminal-ansi",
    primary="ansi_blue",
    secondary="ansi_cyan",
    warning="ansi_yellow",
    error="ansi_red",
    success="ansi_green",
    accent="ansi_cyan",
    foreground="ansi_default",
    background="ansi_default",
    surface="ansi_default",
    panel="ansi_default",
    boost="ansi_default",
    dark=True,
    ansi=True,
    variables={
        "border": "ansi_bright_black",
        "border-blurred": "ansi_black",
        "text": "ansi_default",
        "text-muted": "ansi_bright_black",
        "foreground-muted": "ansi_bright_black",
        "surface-active": "ansi_black",
        "block-cursor-background": "ansi_blue",
        "block-cursor-foreground": "ansi_bright_white",
        "footer-key-foreground": "ansi_blue",
        "ansi-background": "ansi_black",
        "ansi-foreground": "ansi_white",
    },
)

CUSTOM_THEMES: tuple[Theme, ...] = (
    CODEXDECK_BLUE_THEME,
    OBSIDIAN_SLATE_THEME,
    TOKYO_NIGHT_THEME,
    CATPPUCCIN_MOCHA_THEME,
    NORD_THEME,
    GRUVBOX_DARK_THEME,
    TEXTUAL_DARK_THEME,
    TEXTUAL_LIGHT_THEME,
    TERMINAL_ANSI_THEME,
)

THEME_ORDER: tuple[str, ...] = (
    "codexdeck-blue",
    "obsidian-slate",
    "tokyo-night",
    "catppuccin-mocha",
    "nord",
    "gruvbox-dark",
    "textual-dark",
    "textual-light",
    "terminal-ansi",
)

STATE_COLORS: dict[str, str] = {
    "error": "#f87171",
    "warning": "#eab308",
    "success": "#4ade80",
    "info": "#60a5fa",
    "muted": "#7c8fa8",
    "text": "#e2e8f0",
}
LIGHT_STATE_COLORS: dict[str, str] = {
    "error": "#cf222e",
    "warning": "#9a6700",
    "success": "#1a7f37",
    "info": "#0969da",
    "muted": "#59636e",
    "text": "#1f2328",
}
THEME_STATE_COLORS: dict[str, dict[str, str]] = {
    "codexdeck-blue": STATE_COLORS,
    "obsidian-slate": {
        "error": "#f85149",
        "warning": "#d29922",
        "success": "#3fb950",
        "info": "#58a6ff",
        "muted": "#8b949e",
        "text": "#e6edf3",
    },
    "tokyo-night": {
        "error": "#f7768e",
        "warning": "#e0af68",
        "success": "#9ece6a",
        "info": "#7aa2f7",
        "muted": "#787c99",
        "text": "#c0caf5",
    },
    "catppuccin-mocha": {
        "error": "#f38ba8",
        "warning": "#f9e2af",
        "success": "#a6e3a1",
        "info": "#89b4fa",
        "muted": "#9399b2",
        "text": "#cdd6f4",
    },
    "nord": {
        "error": "#bf616a",
        "warning": "#ebcb8b",
        "success": "#a3be8c",
        "info": "#88c0d0",
        "muted": "#9aa8be",
        "text": "#eceff4",
    },
    "gruvbox-dark": {
        "error": "#fb4934",
        "warning": "#fabd2f",
        "success": "#b8bb26",
        "info": "#83a598",
        "muted": "#a89984",
        "text": "#ebdbb2",
    },
    "textual-dark": {
        "error": "#e5536b",
        "warning": "#e0a538",
        "success": "#4ebf71",
        "info": "#4ea1f3",
        "muted": "#8e8e9a",
        "text": "#e4e4e7",
    },
    "textual-light": LIGHT_STATE_COLORS,
    "terminal-ansi": {
        "error": "red",
        "warning": "yellow",
        "success": "green",
        "info": "cyan",
        "muted": "bright_black",
        "text": "default",
    },
}


def ensure_wt_truecolor(
    use_color: bool = True,
    environ: MutableMapping[str, str] | None = None,
) -> bool:
    """Enable truecolor in Windows Terminal and direct WSL shells."""

    env = os.environ if environ is None else environ
    if not use_color or "NO_COLOR" in env or env.get("COLORTERM"):
        return False
    # PowerShell can launch WSL without forwarding WT_SESSION. Avoid
    # inferring the capability of a remote client or a multiplexer.
    if not env.get("WT_SESSION"):
        if not (env.get("WSL_DISTRO_NAME") or env.get("WSL_INTEROP")):
            return False
        if env.get("TERM") != "xterm-256color":
            return False
        if any(env.get(key) for key in ("SSH_CONNECTION", "SSH_TTY", "SSH_CLIENT", "TMUX", "STY")):
            return False
    env["COLORTERM"] = "truecolor"
    return True


def state_colors(dark: bool, theme_name: str = "") -> Mapping[str, str]:
    """Return semantic state colors adapted to theme polarity and palette."""

    if not dark:
        return LIGHT_STATE_COLORS
    return THEME_STATE_COLORS.get(theme_name, STATE_COLORS)
