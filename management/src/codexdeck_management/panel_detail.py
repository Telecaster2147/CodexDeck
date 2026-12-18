"""Quota row styling, detail rendering and available actions."""

from __future__ import annotations

from codexdeck.presentation.tui.theme import state_colors

from codex_auto import quota


class QuotaDetailMixin:
    """Quota row styling, detail rendering and available actions."""

    def _semantic_style(self, token: str) -> str:
        if not token or token == "dim":
            return token
        try:
            if self.screen.has_class("monochrome"):
                return token
            theme = self.app.current_theme
            if theme.ansi:
                return token
            colors = state_colors(theme.dark, theme.name)
            return {
                "cyan": colors["info"],
                "green": colors["success"],
                "yellow": colors["warning"],
                "red": colors["error"],
            }.get(token, token)
        except Exception:
            return token

    def _track_style(self) -> str:
        try:
            if self.screen.has_class("monochrome"):
                return "dim"
            theme = self.app.current_theme
            if theme.ansi:
                return "dim"
            muted = state_colors(theme.dark, theme.name).get("muted", "#64748b")
            return f"dim {muted}"
        except Exception:
            return "dim"

    def _outside_group(self, row: quota.QuotaRow) -> bool:
        view = self._view
        return bool(view and view.group and not view.issue and not row.in_scope)
