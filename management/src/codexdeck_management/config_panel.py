"""Embedded F4 Shared Config Center (live inspection, conflict resolution, direct editing, sync)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from codexdeck.presentation.tui.theme import state_colors
from codexdeck.utils import operator_text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, DataTable, Input, Select, Static

from codex_auto import config_edit, config_sync
from codex_auto.config_fields import DEFAULT_GROUPS, GROUPS
from codex_auto.constants import auto_directory

from . import config_panel_view as view
from .i18n import normalize_lang
from .panel_common import Choice, ChoiceDialog, MarkedCheckbox
from .tasks import submit

_STATUS_CLASSES = {
    "failed": "status-error",
    "edit_invalid": "status-error",
    "refresh_needed": "status-warning",
    "group_changed": "status-warning",
    "edit_stale": "status-warning",
    "busy": "status-warning",
    "empty_groups": "status-warning",
    "applied": "status-success",
    "edit_applied": "status-success",
    "saved": "status-success",
    "working": "status-info",
    "edit_preview_ready": "status-info",
    "review": "status-info",
}
_ALL_STATUS_CLASSES = ("status-error", "status-warning", "status-success", "status-info")
_ALL_TARGETS = "__all__"


def _theme_colors(widget: Any) -> Mapping[str, str]:
    try:
        theme = widget.app.current_theme
        return state_colors(theme.dark, theme.name)
    except Exception:
        return state_colors(True)


def _refresh_select(selector: Select[Any], options: list[tuple[Any, str]], value: Any) -> None:
    with selector.prevent(Select.Changed):
        selector.set_options(options)
        selector.value = value
        if value is Select.NULL:
            label = selector.prompt
        else:
            label = next((prompt for prompt, opt_val in options if opt_val == value), "")
        try:
            selector.query_one("SelectCurrent").update(label)
        except NoMatches:
            pass


class _FieldTable(DataTable):
    """Field inventory table with vim-style j/k row navigation."""

    BINDINGS = [
        Binding("j", "cursor_down", "Next Field", show=False),
        Binding("k", "cursor_up", "Previous Field", show=False),
    ]


class ConfigPanel(Vertical):
    """Embedded F4 Configuration Center widget."""

    def __init__(
        self,
        directory: Path | None = None,
        *,
        lang: str = "zh",
        auto_load: bool = False,
        id: str | None = None,
        directory_provider: Callable[[], Path] | None = None,
    ) -> None:
        super().__init__(id=id)
        self._explicit_directory = directory
        self._directory_provider = directory_provider or auto_directory
        self._lang = normalize_lang(lang)
        self._auto_load = auto_load
        self._loaded = False
        self._available = True
        self._enabled = False
        self._saved_groups: tuple[str, ...] = tuple(DEFAULT_GROUPS)
        self._working = False
        self._rebuilding_table = False
        self._syncing_editor = False

        self._snapshot: config_edit.ConfigSnapshot | None = None
        self._selected_field: str | None = None
        self._revealed_field: str | None = None

        self._plan: config_sync.Plan | None = None
        self._conflict_options: dict[str, dict[str, bool]] = {}
        self._resolutions: dict[str, str] = {}

        self._edit_plan: config_edit.EditPlan | None = None
        self._edit_target: str = _ALL_TARGETS

        self._status_key: str = "ready"
        self._status_raw: str | None = None
        self._status_tone: str | None = None
        self._last_width: int = 120

    @property
    def directory(self) -> Path:
        if self._explicit_directory is not None:
            return self._explicit_directory
        return self._directory_provider()

    def _text(self, key: str) -> str:
        return view.config_text(self._lang, key)

    def compose(self) -> ComposeResult:
        with Vertical(id="config-pinned-bar"):
            with Horizontal(id="config-action-row"):
                yield Button(self._text("refresh"), id="config-refresh")
                yield Button(self._text("preview"), id="config-preview", variant="primary")
                yield Button(
                    self._text("apply"),
                    id="config-apply",
                    variant="warning",
                    disabled=True,
                )
                yield Button(self._text("save"), id="config-save")
                yield Static(self._text("cli_hint"), id="config-cli-hint", markup=False)
            yield Static(self._text("ready"), id="config-status", markup=False)

        with VerticalScroll(id="config-scroll-shell"):
            with Vertical(id="config-topbar"):
                with Horizontal(id="config-cat-row"):
                    for group in GROUPS:
                        yield MarkedCheckbox(
                            view.group_label(group, self._lang),
                            group in self._saved_groups,
                            compact=True,
                            id=f"config-group-{group}",
                        )
                    yield MarkedCheckbox(
                        self._text("auto"),
                        self._enabled,
                        compact=True,
                        id="config-auto",
                    )

            with Horizontal(id="config-workspace"):
                with Vertical(id="config-left-pane"):
                    yield Static(
                        self._text("list_title").format(count=0),
                        id="config-list-title",
                        classes="config-pane-title",
                        markup=False,
                    )
                    yield _FieldTable(
                        id="config-field-table",
                        cursor_type="row",
                        zebra_stripes=False,
                    )

                with VerticalScroll(id="config-right-pane"):
                    yield Static(
                        self._text("no_field_selected"),
                        id="config-field-header",
                    )

                    # Section 1: Per-Home live values + Preset reveal toggle
                    with Vertical(id="config-homes-section", classes="config-section"):
                        yield Static(
                            self._text("homes_title"),
                            id="config-homes-title",
                            classes="config-section-title",
                            markup=False,
                        )
                        yield Static("", id="config-field-homes")
                        with Horizontal(id="config-reveal-row"):
                            yield Button(self._text("reveal_preset"), id="config-reveal-preset")

                    # Section 2: Visual conflict resolution (shown only when field has conflict)
                    with Vertical(id="config-conflict-section", classes="config-section"):
                        yield Static(
                            self._text("conflict_title"),
                            id="config-conflict-title",
                            classes="config-section-title",
                            markup=False,
                        )
                        yield Static("", id="config-conflict-label")
                        yield Select(
                            [],
                            prompt=self._text("source"),
                            allow_blank=True,
                            compact=True,
                            id="config-conflict-select",
                        )
                        with Horizontal(id="config-conflict-actions"):
                            yield Static("", id="config-conflict-note", markup=False)
                            yield Button(self._text("next_conflict"), id="config-next-conflict")

                    # Section 3: Direct configuration editor
                    with Vertical(id="config-edit-section", classes="config-section"):
                        yield Static(
                            self._text("edit_title"),
                            id="config-edit-title",
                            classes="config-section-title",
                            markup=False,
                        )
                        with Horizontal(id="config-edit-scope-row"):
                            yield Static(
                                self._text("edit_target_label"),
                                id="config-edit-target-label",
                                markup=False,
                            )
                            yield Select(
                                [(self._text("all_managed_homes"), _ALL_TARGETS)],
                                value=_ALL_TARGETS,
                                allow_blank=False,
                                compact=True,
                                id="config-edit-target",
                            )
                        with Vertical(id="config-edit-value-row"):
                            yield Select(
                                [("true", "true"), ("false", "false")],
                                prompt=self._text("edit_select_prompt"),
                                allow_blank=True,
                                compact=True,
                                id="config-edit-select",
                            )
                            yield Input(placeholder="", id="config-edit-input")
                            yield Static("", id="config-edit-hint", markup=False)
                        with Horizontal(id="config-edit-actions"):
                            yield Button(
                                self._text("edit_preview_btn"),
                                id="config-edit-preview",
                                variant="primary",
                            )
                            yield Button(
                                self._text("edit_apply_btn"),
                                id="config-edit-apply",
                                variant="warning",
                                disabled=True,
                            )
                            yield Button(
                                self._text("edit_clear_btn"),
                                id="config-edit-clear",
                            )
                        yield Static("", id="config-edit-preview-box")

                    # Section 4: Sync preview
                    with Vertical(id="config-sync-preview-section", classes="config-section"):
                        yield Static(
                            self._text("sync_preview_title"),
                            id="config-sync-preview-title",
                            classes="config-section-title",
                            markup=False,
                        )
                        yield Static(
                            self._text("sync_preview_empty"),
                            id="config-sync-preview",
                        )


class ConfigSyncScreen(ModalScreen):
    CSS_PATH = "config_panel.tcss"
    BINDINGS = [("escape", "close", "Close")]
    AUTO_FOCUS = "#config-preview"

    def __init__(self, directory: Path, lang: str) -> None:
        super().__init__()
        self.directory = directory
        self.lang = lang
        self._available = True
        try:
            self._enabled, self._saved_groups = config_sync.preferences(directory)
        except (OSError, ValueError):
            self._available = False
            self._enabled, self._saved_groups = False, ()
        self._working = False
        self._plan: config_sync.Plan | None = None
        self._options: dict[str, dict[str, bool]] = {}
        self._resolutions: dict[str, str] = {}

    def _text(self, key: str) -> str:
        return view.config_text(self.lang, key)

    def compose(self) -> ComposeResult:
        return view.compose_dialog(self.lang, self._enabled, self._saved_groups, self._available)

    def on_mount(self) -> None:
        self._sync_screen_classes()
        for action in self.query("#config-actions Button"):
            action.styles.line_pad = 0
        self._status("failed" if not self._available else ("ready" if self._groups() else "empty_groups"))
        self._controls()

    def on_resize(self, _event: events.Resize) -> None:
        self._sync_screen_classes()

    def _sync_screen_classes(self) -> None:
        try:
            mono = self.app.default_screen.has_class("monochrome") or bool(
                getattr(self.app, "no_color", False)
            )
        except Exception:
            mono = False
        self.set_class(mono, "monochrome")

    def _groups(self) -> tuple[str, ...]:
        return tuple(group for group in GROUPS
                     if self.query_one(f"#config-group-{group}", Checkbox).value)

    def _controls(self) -> None:
        locked = self._working or not self._available
        groups = self._groups()
        for widget in self.query("MarkedCheckbox, Select"):
            widget.disabled = locked
        self.query_one("#config-preview", Button).disabled = locked or not groups
        self.query_one("#config-save", Button).disabled = locked or not groups
        self.query_one("#config-close", Button).disabled = self._working
        plan = self._plan
        self.query_one("#config-apply", Button).disabled = locked or not (
            plan and (any(plan.changes.values()) or plan.baseline_changed)
        )

    def _status(self, key: str) -> None:
        widget = self.query_one("#config-status", Static)
        widget.update(self._text(key))
        tone = _STATUS_CLASSES.get(key)
        for cls in _ALL_STATUS_CLASSES:
            widget.set_class(cls == tone, cls)

    def action_close(self) -> None:
        if not self._working:
            self.dismiss()

    async def _clear_preview(self) -> None:
        self._plan = None
        self._options.clear()
        self._resolutions.clear()
        summary = self.query_one("#config-summary", Static)
        summary.update("")
        summary.remove_class("stale")
        await self.query_one("#config-conflicts", Vertical).remove_children()

    @on(Checkbox.Changed, "MarkedCheckbox")
    async def _group_changed(self, event: Checkbox.Changed) -> None:
        if (event.checkbox.id or "").startswith("config-group-"):
            summary_text = str(self.query_one("#config-summary", Static).content)
            had_preview = self._plan is not None or bool(self._options) or bool(summary_text)
            await self._clear_preview()
            if not self._groups():
                self._status("empty_groups")
            elif had_preview:
                self._status("refresh")
            else:
                self._status("ready")
            self._controls()

    @on(Select.Changed, "#config-conflicts Select")
    def _source_changed(self, event: Select.Changed) -> None:
        if event.select.parent is not self.query_one("#config-conflicts", Vertical):
            return
        index = int((event.select.id or "").removeprefix("config-source-"))
        if index >= len(self._options):
            return
        field = tuple(self._options)[index]
        source = event.value if isinstance(event.value, str) else None
        if source == self._resolutions.get(field):
            return
        if source is None:
            self._resolutions.pop(field, None)
        else:
            self._resolutions[field] = source
        try:
            label = self.query_one(f"#config-conflict-label-{index}", Static)
            label.update(view.conflict_label_text(field, source))
            label.set_class(source is not None, "resolved")
        except NoMatches:
            pass
        self._plan = None
        summary = self.query_one("#config-summary", Static)
        if str(summary.content):
            summary.add_class("stale")
        self._status("refresh")
        self._controls()

    def _scroll_preview_into_view(self) -> None:
        try:
            summary = self.query_one("#config-summary", Static)
            if not str(summary.content):
                return
            summary.scroll_visible(top=True, animate=False)
        except NoMatches:
            pass

    async def _show_plan(self, plan: config_sync.Plan) -> None:
        for field, homes in plan.conflicts.items():
            self._options[field] = {home: home in plan.deletions.get(field, ()) for home in homes}
            if self._resolutions.get(field) not in self._options[field]:
                self._resolutions.pop(field, None)
        self._plan = plan
        summary = self.query_one("#config-summary", Static)
        summary.update(view.plan_summary(self.lang, plan))
        summary.remove_class("stale")
        conflicts = self.query_one("#config-conflicts", Vertical)
        await conflicts.remove_children()
        await conflicts.mount(*(
            widget for index, (field, homes) in enumerate(self._options.items())
            for widget in view.conflict_controls(self.lang, index, field, homes, self._resolutions.get(field))
        ))
        self._working = False
        self._status("review")
        self._controls()
        self.call_after_refresh(self._scroll_preview_into_view)

    def _run(self, work, done, *, lane="exclusive") -> None:
        def failed(_error: str) -> None:
            self._working = False
            self._status("failed")
            self._controls()

        if submit(self, view.CONFIG_TITLE[self.lang], work, done, failed=failed, lane=lane):
            self._working = True
            self._status("working")
            self._controls()
        else:
            self._status("busy")

    def _preview(self) -> None:
        groups, resolutions = self._groups(), self._resolutions.copy()
        self._plan = None
        self._run(lambda _: config_sync.preview(self.directory, groups, resolutions),
                  lambda plan: self.call_later(self._show_plan, plan), lane="read")
        self._controls()

    async def _applied(self) -> None:
        await self._clear_preview()
        self._working = False
        self._status("applied")
        self._controls()

    def _apply(self) -> None:
        if self._plan is not None:
            plan, self._plan = self._plan, None
            self._run(lambda _: config_sync.apply(plan), lambda _: self.call_later(self._applied))
            self._controls()

    def _save(self) -> None:
        enabled = self.query_one("#config-auto", Checkbox).value
        groups = self._groups()

        def saved(_result) -> None:
            self._enabled, self._saved_groups = enabled, groups
            self._working = False
            self._status("saved")
            self._controls()

        def confirm(choice: str | None) -> None:
            if choice == "config-enable":
                self._run(lambda _: config_sync.save_preferences(self.directory, enabled, groups), saved)

        if enabled and (not self._enabled or set(groups).difference(self._saved_groups)):
            title = self._text("expand" if self._enabled else "enable")
            self.app.push_screen(ChoiceDialog(title, self._text("warning"), (
                Choice("config-enable", self._text("save"), "warning"),
            )), confirm)
        else:
            confirm("config-enable")

    @on(Button.Pressed)
    def _choose(self, event: Button.Pressed) -> None:
        event.stop()
        actions = {
            "config-preview": self._preview, "config-apply": self._apply,
            "config-save": self._save, "config-close": self.action_close,
        }
        if not self._working and event.button.id in actions:
            actions[event.button.id]()
