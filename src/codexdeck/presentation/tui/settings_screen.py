"""Interactive settings and live preference updates."""

from __future__ import annotations

from collections.abc import Callable

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Label, Select, Static

from codexdeck.preferences import CodexDeckPreferences
from codexdeck.presentation.tui.i18n import normalize_language, t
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

    def compose(self) -> ComposeResult:
        lang = normalize_language(self.preferences.language)
        with Container(id="settings-dialog"):
            with Horizontal(id="settings-header"):
                yield Label(t("app.brand", lang), id="settings-brand")
                yield Label(t("settings.title", lang), id="settings-title")
                yield Label(f"v{self.version}", id="settings-version")
            yield Static(t("settings.subtitle", lang), id="settings-subtitle")
            with VerticalScroll(id="settings-scroll"):
                yield Static(
                    t("settings.section_language", lang),
                    id="settings-sec-language",
                    classes="setting-section",
                )
                with Horizontal(classes="setting-row"):
                    with Vertical(classes="setting-copy"):
                        yield Static(
                            t("settings.label_language", lang),
                            id="settings-lbl-language",
                            classes="setting-label",
                        )
                        yield Static(
                            t("settings.detail_language", lang),
                            id="settings-det-language",
                            classes="setting-detail",
                        )
                    yield Select(
                        (("中文", "zh"), ("English", "en")),
                        value=lang,
                        allow_blank=False,
                        id="language-select",
                    )
                with Horizontal(classes="setting-row"):
                    with Vertical(classes="setting-copy"):
                        yield Static(
                            t("settings.label_theme", lang),
                            id="settings-lbl-theme",
                            classes="setting-label",
                        )
                        yield Static(
                            t("settings.detail_theme", lang),
                            id="settings-det-theme",
                            classes="setting-detail",
                        )
                    yield Select(
                        self._theme_options(lang),
                        value=self.preferences.theme,
                        allow_blank=False,
                        id="theme-select",
                    )
                yield Static(
                    t("settings.section_startup", lang),
                    id="settings-sec-startup",
                    classes="setting-section",
                )
                yield self._switch_row(
                    "startup",
                    t("settings.label_startup", lang),
                    t("settings.detail_startup", lang),
                    "startup-animation-switch",
                    self.preferences.startup_animation,
                    lang,
                )
                yield Static(
                    t("settings.section_view", lang),
                    id="settings-sec-view",
                    classes="setting-section",
                )
                yield self._switch_row(
                    "grouped",
                    t("settings.label_grouped", lang),
                    t("settings.detail_grouped", lang),
                    "group-sessions-switch",
                    self.preferences.group_sessions,
                    lang,
                )
                yield self._switch_row(
                    "hidden",
                    t("settings.label_hidden", lang),
                    t("settings.detail_hidden", lang),
                    "show-hidden-switch",
                    self.preferences.show_hidden_sessions,
                    lang,
                )
                yield Static(
                    t("settings.section_reading", lang),
                    id="settings-sec-reading",
                    classes="setting-section",
                )
                yield self._switch_row(
                    "follow",
                    t("settings.label_follow", lang),
                    t("settings.detail_follow", lang),
                    "follow-output-switch",
                    self.preferences.follow_output,
                    lang,
                )
                yield self._switch_row(
                    "notifications",
                    t("settings.label_notifications", lang),
                    t("settings.detail_notifications", lang),
                    "notifications-switch",
                    self.preferences.notifications,
                    lang,
                )
            with Horizontal(id="settings-hint"):
                yield Static(self._status_label(lang), id="settings-save-state")
                yield Static(t("settings.close_hint", lang), id="settings-actions")
