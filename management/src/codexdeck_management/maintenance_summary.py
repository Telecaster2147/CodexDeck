"""Maintenance result summaries, risk explanations and plan metrics."""

from __future__ import annotations

from collections.abc import Mapping

from codexdeck.presentation.tui.theme import state_colors

from .i18n import MAINT, normalize_lang, op_label, state_label
from .maintenance_history_view import HISTORY_TOOLS, RECOVERY_TOOL, history_lines, recovery_lines
from .sessions import fmt_size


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


def status_text(rows: list[dict], lang: str = "zh") -> str:
    norm = normalize_lang(lang)
    strings = MAINT[norm]
    lines: list[str] = []
    for row in rows:
        lines.append(f"{op_label(row['op'], norm)} · {state_label(row['state'], norm)}")
        if row.get("error"):
            lines.append(row["error"])
        result = row.get("result")
        if isinstance(result, dict):
            for key, label in (
                ("deleted", strings["result_deleted"]),
                ("saved", strings["result_saved"]),
            ):
                if key in result:
                    value = result[key]
                    if key == "saved":
                        sign = "-" if value < 0 else ""
                        value = f"{sign}{fmt_size(abs(value))}"
                    lines.append(f"  {label}: {value}")
            lines.extend(
                f"  {strings['result_retained']} {path}" for path in result.get("retained", [])
            )
            if row["op"] == "vacuum":
                lines.extend(
                    f"  {item['path']} · {item['error']}"
                    for item in result.get("targets", []) if item.get("error")
                )
            else:
                for item in result.get("failed", []):
                    tid = item.get("id", strings["session_fallback"])
                    err = item.get("error", strings["failed_fallback"])
                    lines.append(f"  {tid} · {err}")
            if row["op"] in HISTORY_TOOLS:
                lines.extend(f"  {line}" for line in history_lines(row["op"], result, norm))
            elif row["op"] == RECOVERY_TOOL:
                lines.extend(f"  {line}" for line in recovery_lines(result, norm))
            else:
                lines.extend(_result_homes(result.get("homes", []), strings["checked_ok"]))
            remaining = result.get("remaining_candidates")
            if remaining:
                lines.append(f"  {strings['remaining_candidates']} {remaining['target_count']}")
            lines.extend(
                f"  {strings['remaining_confirmed']} {tid}"
                for tid in result.get("remaining_confirmed_targets", [])
            )
        elif isinstance(result, list):
            lines.extend(_result_homes(result, strings["checked_ok"]))
    return "\n".join(lines)
