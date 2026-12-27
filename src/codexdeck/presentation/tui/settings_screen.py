"""Interactive settings and live preference updates."""

from __future__ import annotations

from collections.abc import Callable

from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Label, Select, Static, Switch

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

    @staticmethod
    def _switch_row(
        key: str,
        label: str,
        detail: str,
        switch_id: str,
        value: bool,
        language: str,
    ) -> Horizontal:
        row = Horizontal(classes="setting-row")
        row.compose_add_child(
            Vertical(
                Static(label, id=f"settings-lbl-{key}", classes="setting-label"),
                Static(detail, id=f"settings-det-{key}", classes="setting-detail"),
                classes="setting-copy",
            )
        )
        row.compose_add_child(
            Static(
                t("settings.switch_on" if value else "settings.switch_off", language),
                classes="switch-state is-on" if value else "switch-state is-off",
            )
        )
        row.compose_add_child(Switch(value=value, id=switch_id))
        return row

    def _status_label(self, language: str) -> str:
        if self._last_save_error:
            return t("status.settings_save_failed", language, error=self._last_save_error)
        has_file = getattr(self.app, "preferences_file", None) is not None if self.is_mounted else True
        return t("settings.live_saved" if has_file else "settings.live_memory", language)

    def on_mount(self) -> None:
        self._sync_screen_classes(self.app.size.width, self.app.size.height)
        self.query_one("#language-select", Select).focus()

    def on_resize(self, event: events.Resize) -> None:
        self._sync_screen_classes(event.size.width, event.size.height)

    def _sync_screen_classes(self, width: int, height: int) -> None:
        self.set_class(width < 64, "narrow")
        self.set_class(height < 24, "short")
        default_screen = getattr(self.app, "default_screen", None)
        self.set_class(
            bool(default_screen is not None and default_screen.has_class("monochrome")),
            "monochrome",
        )

    def action_close(self) -> None:
        self.dismiss(self._selected_preferences())

    def on_switch_changed(self, event: Switch.Changed) -> None:
        if self._suppress_events:
            return
        lang = normalize_language(str(self.query_one("#language-select", Select).value))
        if isinstance(event.switch.parent, Horizontal):
            state_label = event.switch.parent.query_one(".switch-state", Static)
            state_label.update(
                t("settings.switch_on" if event.value else "settings.switch_off", lang)
            )
            state_label.set_class(event.value, "is-on")
            state_label.set_class(not event.value, "is-off")
        self._apply_live()

    def on_select_changed(self, event: Select.Changed) -> None:
        if self._suppress_events:
            return
        if event.select.id in {"theme-select", "language-select"}:
            self._apply_live()
            if event.select.id == "language-select":
                self._refresh_labels(normalize_language(str(event.value)))

    def _refresh_labels(self, language: str) -> None:
        self._suppress_events = True
        try:
            self.query_one("#settings-title", Label).update(t("settings.title", language))
            self.query_one("#settings-subtitle", Static).update(t("settings.subtitle", language))
            self.query_one("#settings-actions", Static).update(t("settings.close_hint", language))
            for key in ("language", "startup", "view", "reading"):
                self.query_one(f"#settings-sec-{key}", Static).update(
                    t(f"settings.section_{key}", language)
                )
            for key in ("language", "theme", "startup", "grouped", "hidden", "follow", "notifications"):
                self.query_one(f"#settings-lbl-{key}", Static).update(
                    t(f"settings.label_{key}", language)
                )
                self.query_one(f"#settings-det-{key}", Static).update(
                    t(f"settings.detail_{key}", language)
                )
            for switch in self.query(Switch):
                if isinstance(switch.parent, Horizontal):
                    state_label = switch.parent.query_one(".switch-state", Static)
                    state_label.update(
                        t("settings.switch_on" if switch.value else "settings.switch_off", language)
                    )
                    state_label.set_class(switch.value, "is-on")
                    state_label.set_class(not switch.value, "is-off")
            theme_select = self.query_one("#theme-select", Select)
            current_theme = str(theme_select.value)
            theme_select.set_options(self._theme_options(language))
            theme_select.value = current_theme
            self.query_one("#settings-save-state", Static).update(self._status_label(language))
        finally:
            self._suppress_events = False

    def _apply_live(self) -> None:
        prefs = self._selected_preferences()
        self.preferences = prefs
        error = ""
        if self._on_change is not None:
            error = self._on_change(prefs) or ""
        elif hasattr(self.app, "_apply_live_preferences"):
            error = self.app._apply_live_preferences(prefs) or ""
        self._last_save_error = error
        self.query_one("#settings-save-state", Static).update(
            self._status_label(normalize_language(prefs.language))
        )

    def _selected_preferences(self) -> CodexDeckPreferences:
        return CodexDeckPreferences(
            startup_animation=self.query_one("#startup-animation-switch", Switch).value,
            group_sessions=self.query_one("#group-sessions-switch", Switch).value,
            show_hidden_sessions=self.query_one("#show-hidden-switch", Switch).value,
            follow_output=self.query_one("#follow-output-switch", Switch).value,
            notifications=self.query_one("#notifications-switch", Switch).value,
            theme=str(self.query_one("#theme-select", Select).value),
            language=normalize_language(str(self.query_one("#language-select", Select).value)),
        )
