"""Interactive settings and live preference updates."""

from __future__ import annotations

from collections.abc import Callable

from textual.binding import Binding
from textual.screen import ModalScreen

from codexdeck.preferences import CodexDeckPreferences
from codexdeck.presentation.tui.i18n import t
from codexdeck.presentation.tui.theme import THEME_ORDER


class SettingsScreen(ModalScreen[CodexDeckPreferences]):
    """Live-apply persistent settings surface for CodexDeck-owned preferences."""

    BINDINGS = [
        Binding("escape,q", "close", "关闭"),
    ]

    def __init__(
        self,
        *,
        preferences: CodexDeckPreferences,
        version: str,
        on_change: Callable[[CodexDeckPreferences], str | None] | None = None,
    ) -> None:
        super().__init__()
        self.preferences = preferences
        self.version = version
        self._on_change = on_change
        self._suppress_events = False
        self._last_save_error = ""

    @staticmethod
    def _theme_options(language: str) -> list[tuple[str, str]]:
        return [(t(f"theme.{name}", language), name) for name in THEME_ORDER]
