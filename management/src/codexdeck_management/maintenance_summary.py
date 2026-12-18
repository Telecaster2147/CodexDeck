"""Maintenance result summaries, risk explanations and plan metrics."""

from __future__ import annotations

from collections.abc import Mapping

from codexdeck.presentation.tui.theme import state_colors

from .i18n import normalize_lang


def _theme_colors(widget) -> Mapping[str, str]:
    try:
        theme = widget.app.current_theme
        return state_colors(theme.dark, theme.name)
    except Exception:
        return state_colors(True)


def _is_monochrome(widget) -> bool:
    try:
        return widget.app.default_screen.has_class("monochrome") or bool(
            getattr(widget.app, "no_color", False)
        )
    except Exception:
        return False


def _app_lang(widget, explicit: str | None = None) -> str:
    if explicit is not None:
        return normalize_lang(explicit)
    try:
        return normalize_lang(getattr(widget.app, "language", "zh"))
    except LookupError:
        return "zh"


def _result_homes(rows: list, checked_ok: str) -> list[str]:
    lines = []
    for row in rows:
        if isinstance(row, str):
            lines.append(f"  {row}")
        elif isinstance(row, dict) and row.get("codex_home"):
            counts = ", ".join(
                f"{key} {value}"
                for key, value in row.items()
                if isinstance(value, int) and value and not isinstance(value, bool)
            )
            lines.append(f"  {row['codex_home']} · {counts or checked_ok}")
    return lines
