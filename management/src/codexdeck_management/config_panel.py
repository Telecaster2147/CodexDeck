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

    def on_mount(self) -> None:
        self.update_size_class(self.app.size.width, self.app.size.height)
        for btn in self.query("Button"):
            btn.styles.line_pad = 0
        self._hide_dynamic_sections()
        if self._auto_load:
            self.ensure_loaded()

    def _hide_dynamic_sections(self) -> None:
        self.query_one("#config-reveal-row").display = False
        self.query_one("#config-conflict-section").display = False
        self.query_one("#config-edit-preview-box").display = False
        self.query_one("#config-edit-select").display = False
        self.query_one("#config-edit-input").display = False
        self.query_one("#config-next-conflict").display = False

    def update_size_class(self, width: int, _height: int = 30) -> None:
        self._last_width = width
        wide = width >= 100
        self.set_class(wide, "config-wide")
        self.set_class(not wide, "config-narrow")
        self.set_class(width < 64, "config-very-narrow")
        if self.is_mounted and self._snapshot is not None:
            self._rebuild_table(preserve_selection=True)

    def ensure_loaded(self) -> None:
        if not self.is_mounted:
            return
        if not self._loaded:
            self._loaded = True
            self._load_initial_sync()
        self._controls()

    def _load_initial_sync(self) -> None:
        self._available = True
        try:
            enabled, saved_groups = config_sync.preferences(self.directory)
            self._enabled, self._saved_groups = enabled, saved_groups
        except (OSError, ValueError):
            self._available = False
            self._enabled, self._saved_groups = False, tuple(DEFAULT_GROUPS)

        for group in GROUPS:
            cb = self.query_one(f"#config-group-{group}", Checkbox)
            with cb.prevent(Checkbox.Changed):
                cb.value = group in self._saved_groups
        auto_cb = self.query_one("#config-auto", Checkbox)
        with auto_cb.prevent(Checkbox.Changed):
            auto_cb.value = self._enabled

        if not self._available:
            self._snapshot = None
            self._set_status("failed")
            self._rebuild_table(preserve_selection=False)
            self._render_detail()
            return

        try:
            self._snapshot = config_edit.inspect_homes(self.directory, GROUPS)
        except (OSError, ValueError):
            self._snapshot = None
            self._set_status("failed")
            self._rebuild_table(preserve_selection=False)
            self._render_detail()
            return

        self._sync_target_options()
        self._rebuild_table(preserve_selection=True)
        self._render_detail()
        self._set_status("ready" if self._groups() else "empty_groups")

    def apply_language(self, lang: str) -> None:
        self._lang = normalize_lang(lang)
        if not self.is_mounted:
            return
        for group in GROUPS:
            self.query_one(f"#config-group-{group}", Checkbox).label = view.group_label(
                group, self._lang
            )
        self.query_one("#config-auto", Checkbox).label = self._text("auto")
        self.query_one("#config-refresh", Button).label = self._text("refresh")
        self.query_one("#config-preview", Button).label = self._text("preview")
        self.query_one("#config-apply", Button).label = self._text("apply")
        self.query_one("#config-save", Button).label = self._text("save")
        self.query_one("#config-cli-hint", Static).update(self._text("cli_hint"))
        self.query_one("#config-homes-title", Static).update(self._text("homes_title"))
        self.query_one("#config-conflict-title", Static).update(self._text("conflict_title"))
        self.query_one("#config-next-conflict", Button).label = self._text("next_conflict")
        self.query_one("#config-edit-title", Static).update(self._text("edit_title"))
        self.query_one("#config-edit-target-label", Static).update(self._text("edit_target_label"))
        self.query_one("#config-edit-preview", Button).label = self._text("edit_preview_btn")
        self.query_one("#config-edit-apply", Button).label = self._text("edit_apply_btn")
        self.query_one("#config-edit-clear", Button).label = self._text("edit_clear_btn")
        self.query_one("#config-sync-preview-title", Static).update(
            self._text("sync_preview_title")
        )
        self.query_one("#config-conflict-select", Select).prompt = self._text("source")
        self.query_one("#config-edit-select", Select).prompt = self._text("edit_select_prompt")

        self._sync_target_options()
        self._rebuild_table(preserve_selection=True)
        self._render_detail()
        self._render_sync_preview()
        self._render_status()
        self._controls()

    def _groups(self) -> tuple[str, ...]:
        return tuple(
            group
            for group in GROUPS
            if self.query_one(f"#config-group-{group}", Checkbox).value
        )

    def _set_status(
        self,
        key: str | None = None,
        *,
        raw: str | None = None,
        tone: str | None = None,
    ) -> None:
        if key is not None:
            self._status_key = key
            self._status_raw = None
            self._status_tone = tone or _STATUS_CLASSES.get(key)
        else:
            self._status_raw = raw or ""
            self._status_tone = tone
        self._render_status()

    def _render_status(self) -> None:
        if not self.is_mounted:
            return
        widget = self.query_one("#config-status", Static)
        text = self._status_raw if self._status_raw is not None else self._text(self._status_key)
        widget.update(operator_text(text))
        for cls in _ALL_STATUS_CLASSES:
            widget.set_class(cls == self._status_tone, cls)

    def _controls(self) -> None:
        if not self.is_mounted:
            return
        locked = self._working or not self._available
        groups = self._groups()
        for widget in self.query("MarkedCheckbox, Select, Input"):
            widget.disabled = locked
        self.query_one("#config-refresh", Button).disabled = self._working
        self.query_one("#config-preview", Button).disabled = locked or not groups
        self.query_one("#config-save", Button).disabled = locked or not groups
        plan = self._plan
        self.query_one("#config-apply", Button).disabled = locked or not (
            plan and (any(plan.changes.values()) or plan.baseline_changed)
        )

        row = self._current_row()
        has_row = row is not None and self._snapshot is not None
        editable = bool(row and row.editable)
        self.query_one("#config-edit-preview", Button).disabled = locked or not (has_row and editable)
        self.query_one("#config-edit-apply", Button).disabled = locked or not (
            self._edit_plan is not None and not self._edit_plan.no_op
        )
        can_clear = has_row and row is not None and bool(row.present_homes)
        self.query_one("#config-edit-clear", Button).disabled = locked or not can_clear
        self.query_one("#config-reveal-preset", Button).disabled = self._working
        self.query_one("#config-next-conflict", Button).disabled = self._working

    def _current_row(self) -> config_edit.FieldRow | None:
        if self._snapshot is None or not self._selected_field:
            return None
        return self._snapshot.field_row(self._selected_field)

    def _sync_target_options(self) -> None:
        selector = self.query_one("#config-edit-target", Select)
        options: list[tuple[str, str]] = [(self._text("all_managed_homes"), _ALL_TARGETS)]
        homes = self._snapshot.homes if self._snapshot is not None else ()
        options.extend((operator_text(home), home) for home in homes)
        if self._edit_target != _ALL_TARGETS and self._edit_target not in homes:
            self._edit_target = _ALL_TARGETS
        _refresh_select(selector, options, self._edit_target)

    def _table_column_widths(self) -> tuple[int, int, int]:
        width = self._last_width
        if width >= 100:
            inner = max(34, int((width - 4) * 5 / 11) - 5)
        elif width >= 64:
            inner = max(36, width - 8)
        else:
            inner = max(30, width - 6)
        usable = max(22, inner - 8)
        w_status = 9 if self._lang == "en" else 6
        w_field = max(12, int((usable - w_status) * 0.56))
        w_value = max(6, usable - w_status - w_field)
        return w_field, w_status, w_value

    def _rebuild_table(self, *, preserve_selection: bool) -> None:
        table = self.query_one("#config-field-table", DataTable)
        title = self.query_one("#config-list-title", Static)
        rows = self._snapshot.fields if self._snapshot is not None else ()
        title.update(self._text("list_title").format(count=len(rows)))

        colors = _theme_colors(self)
        w_field, w_status, w_value = self._table_column_widths()
        prev_key = self._selected_field if preserve_selection else None

        self._rebuilding_table = True
        try:
            table.clear(columns=True)
            table.add_column(self._text("col_field"), width=w_field, key="field")
            table.add_column(self._text("col_status"), width=w_status, key="status")
            table.add_column(self._text("col_value"), width=w_value, key="value")
            target_index = 0
            for idx, row in enumerate(rows):
                if row.key == prev_key:
                    target_index = idx
                resolved = row.key in self._resolutions
                badge = view.status_badge(
                    row.status,
                    resolved=resolved,
                    lang=self._lang,
                    colors=colors,
                )
                # Keep table values masked for presets by default (privacy boundary)
                summary = config_edit.field_summary(row, reveal_presets=False, lang=self._lang)
                table.add_row(
                    operator_text(row.key, max_cells=w_field),
                    badge,
                    operator_text(summary, max_cells=w_value),
                    key=row.key,
                )
            if rows:
                self._selected_field = rows[target_index].key
                table.move_cursor(row=target_index, animate=False)
            else:
                self._selected_field = None
        finally:
            self._rebuilding_table = False

    def _is_field_conflicted(self, row: config_edit.FieldRow) -> bool:
        return row.status == "conflict" or row.key in self._conflict_options

    def _all_conflict_fields(self) -> list[str]:
        fields: list[str] = list(self._conflict_options)
        if self._snapshot is not None:
            for row in self._snapshot.fields:
                if row.status == "conflict" and row.key not in fields:
                    fields.append(row.key)
        return fields

    def _render_detail(self, *, reset_inputs: bool = True) -> None:
        if not self.is_mounted:
            return
        colors = _theme_colors(self)
        row = self._current_row()
        header = self.query_one("#config-field-header", Static)
        homes_widget = self.query_one("#config-field-homes", Static)
        reveal_row = self.query_one("#config-reveal-row")
        reveal_btn = self.query_one("#config-reveal-preset", Button)
        conflict_sec = self.query_one("#config-conflict-section")
        edit_sec = self.query_one("#config-edit-section")

        if row is None or self._snapshot is None:
            header.update(
                self._text("no_homes") if self._snapshot is None else self._text("no_field_selected")
            )
            homes_widget.update("")
            reveal_row.display = False
            conflict_sec.display = False
            edit_sec.display = False
            return

        edit_sec.display = True
        header.update(view.field_header_text(row, self._lang, colors))

        revealed = row.sensitive and self._revealed_field == row.key
        selected_source = self._resolutions.get(row.key)
        homes_widget.update(
            view.per_home_values_text(
                self._snapshot,
                row,
                reveal_preset=revealed,
                selected_source=selected_source,
                lang=self._lang,
                colors=colors,
            )
        )

        show_reveal = row.sensitive and bool(row.present_homes)
        reveal_row.display = show_reveal
        if show_reveal:
            reveal_btn.label = self._text("hide_preset" if revealed else "reveal_preset")

        # Section 2: Conflict resolution
        if self._is_field_conflicted(row):
            conflict_sec.display = True
            label_widget = self.query_one("#config-conflict-label", Static)
            label_widget.update(view.conflict_label_text(row.key, selected_source))
            label_widget.set_class(selected_source is not None, "resolved")

            if row.key in self._conflict_options:
                cand_homes = list(self._conflict_options[row.key])
                deletions = [h for h, is_del in self._conflict_options[row.key].items() if is_del]
            else:
                cand_homes = list(self._snapshot.homes)
                deletions = list(row.missing_homes)

            options = view.conflict_options(
                self._snapshot,
                row.key,
                cand_homes,
                deletions=deletions,
                reveal_preset=revealed,
                lang=self._lang,
            )
            selector = self.query_one("#config-conflict-select", Select)
            selector.prompt = self._text("source")
            sel_val = selected_source if selected_source in cand_homes else Select.NULL
            _refresh_select(selector, options, sel_val)

            other_unresolved = [
                f for f in self._all_conflict_fields()
                if f != row.key and f not in self._resolutions
            ]
            note = self.query_one("#config-conflict-note", Static)
            next_btn = self.query_one("#config-next-conflict", Button)
            if other_unresolved:
                note.update(self._text("more_conflicts").format(count=len(other_unresolved)))
                note.display = True
                next_btn.display = True
            else:
                note.update("")
                note.display = False
                next_btn.display = False
        else:
            conflict_sec.display = False

        # Section 3: Direct Editor
        spec = config_edit.field_spec(row.key)
        edit_hint = self.query_one("#config-edit-hint", Static)
        edit_preview_btn = self.query_one("#config-edit-preview", Button)

        edit_hint.update(spec.hint(self._lang))
        edit_preview_btn.display = spec.editable

        if reset_inputs:
            self._populate_editor_inputs(row, spec)

        preview_box = self.query_one("#config-edit-preview-box", Static)
        if self._edit_plan is not None and self._edit_plan.field == row.key:
            preview_box.update(
                view.edit_preview_text(
                    self._edit_plan,
                    reveal_preset=revealed,
                    lang=self._lang,
                    colors=colors,
                )
            )
            preview_box.display = True
        else:
            preview_box.update("")
            preview_box.display = False

    def _sample_value_for_editor(self, row: config_edit.FieldRow) -> object:
        if self._snapshot is None:
            return config_edit.UNSET
        if self._edit_target != _ALL_TARGETS:
            return self._snapshot.value_for(self._edit_target, row.key)
        if row.present_homes:
            return row.values[row.present_homes[0]]
        return config_edit.UNSET

    def _populate_editor_inputs(
        self, row: config_edit.FieldRow, spec: config_edit.FieldSpec
    ) -> None:
        edit_select = self.query_one("#config-edit-select", Select)
        edit_input = self.query_one("#config-edit-input", Input)
        self._syncing_editor = True
        try:
            if not spec.editable:
                edit_select.display = False
                edit_input.display = False
                return
            sample = self._sample_value_for_editor(row)
            if spec.kind in ("bool", "enum"):
                edit_select.display = True
                edit_input.display = False
                choices = ("true", "false") if spec.kind == "bool" else spec.choices
                options = [(choice, choice) for choice in choices]
                prefill = config_edit.format_editable_input(row.key, sample)
                target_val = prefill if prefill in choices else Select.NULL
                _refresh_select(edit_select, options, target_val)
            else:
                edit_select.display = False
                edit_input.display = True
                prefill = config_edit.format_editable_input(row.key, sample)
                with edit_input.prevent(Input.Changed):
                    edit_input.value = prefill
                    edit_input.placeholder = spec.hint(self._lang)
        finally:
            self._syncing_editor = False

    def _render_sync_preview(self) -> None:
        if not self.is_mounted:
            return
        widget = self.query_one("#config-sync-preview", Static)
        if self._plan is None:
            if not str(widget.content):
                widget.update(self._text("sync_preview_empty"))
            return
        colors = _theme_colors(self)
        widget.update(
            view.sync_preview_text(
                self._snapshot,
                self._plan,
                revealed_field=self._revealed_field,
                lang=self._lang,
                colors=colors,
            )
        )
        widget.remove_class("stale")

    def _clear_sync_preview(self) -> None:
        self._plan = None
        self._conflict_options.clear()
        self._resolutions.clear()
        widget = self.query_one("#config-sync-preview", Static)
        widget.update(self._text("sync_preview_empty"))
        widget.remove_class("stale")

    def _clear_edit_preview(self) -> None:
        self._edit_plan = None
        box = self.query_one("#config-edit-preview-box", Static)
        box.update("")
        box.display = False

    def _scroll_widget_into_view(self, widget_id: str) -> None:
        try:
            target = self.query_one(widget_id)
            if target.display:
                target.scroll_visible(top=True, animate=False)
        except NoMatches:
            pass

    def _run(
        self,
        work: Callable[[Any], object],
        done: Callable[[Any], None],
        *,
        lane: str = "exclusive",
        on_error: Callable[[str], None] | None = None,
    ) -> None:
        def failed(error: str) -> None:
            self._working = False
            if on_error is not None:
                on_error(error)
            else:
                self._set_status("failed")
            self._controls()

        if submit(self, view.CONFIG_TITLE[self._lang], work, done, failed=failed, lane=lane):
            self._working = True
            self._set_status("working")
            self._controls()
        else:
            self._set_status("busy")

    # ── Public actions ────────────────────────────────────────────────────

    def refresh_snapshot(self) -> None:
        if self._working:
            return
        directory = self.directory

        def work(_task: Any) -> tuple[bool, tuple[str, ...], config_edit.ConfigSnapshot]:
            enabled, saved_groups = config_sync.preferences(directory)
            snap = config_edit.inspect_homes(directory, GROUPS)
            return enabled, saved_groups, snap

        def done(result: tuple[bool, tuple[str, ...], config_edit.ConfigSnapshot]) -> None:
            enabled, saved_groups, snap = result
            self._available = True
            self._enabled, self._saved_groups = enabled, saved_groups
            self._snapshot = snap
            self._revealed_field = None
            self._clear_edit_preview()
            self._sync_target_options()
            self._rebuild_table(preserve_selection=True)
            self._render_detail()
            self._working = False
            self._set_status("ready" if self._groups() else "empty_groups")
            self._controls()

        self._run(work, done, lane="read")

    def _preview_sync(self) -> None:
        groups = self._groups()
        if not groups:
            self._set_status("empty_groups")
            self._controls()
            return
        resolutions = self._resolutions.copy()
        directory = self.directory
        self._plan = None

        def work(_task: Any) -> tuple[config_edit.ConfigSnapshot, config_sync.Plan]:
            snap = config_edit.inspect_homes(directory, GROUPS)
            plan = config_sync.preview(directory, groups, resolutions)
            return snap, plan

        def done(result: tuple[config_edit.ConfigSnapshot, config_sync.Plan]) -> None:
            snap, plan = result
            self._snapshot = snap
            self._conflict_options.clear()
            for field, homes in plan.conflicts.items():
                self._conflict_options[field] = {
                    home: home in plan.deletions.get(field, ()) for home in homes
                }
                if self._resolutions.get(field) not in self._conflict_options[field]:
                    self._resolutions.pop(field, None)
            self._plan = plan
            self._sync_target_options()
            self._rebuild_table(preserve_selection=True)
            self._render_detail(reset_inputs=False)
            self._render_sync_preview()
            self._working = False
            self._set_status("review")
            self._controls()
            self.call_after_refresh(self._scroll_widget_into_view, "#config-sync-preview-section")

        self._run(work, done, lane="read")

    def _apply_sync(self) -> None:
        if self._plan is None:
            return
        plan, self._plan = self._plan, None
        directory = self.directory

        def work(_task: Any) -> config_edit.ConfigSnapshot:
            config_sync.apply(plan)
            return config_edit.inspect_homes(directory, GROUPS)

        def done(snap: config_edit.ConfigSnapshot) -> None:
            self._snapshot = snap
            self._revealed_field = None
            self._clear_sync_preview()
            self._clear_edit_preview()
            self._sync_target_options()
            self._rebuild_table(preserve_selection=True)
            self._render_detail()
            self._working = False
            self._set_status("applied")
            self._controls()

        self._run(work, done, lane="exclusive")

    def _save_preferences(self) -> None:
        enabled = self.query_one("#config-auto", Checkbox).value
        groups = self._groups()
        if not groups:
            self._set_status("empty_groups")
            self._controls()
            return
        directory = self.directory

        def saved(_result: object) -> None:
            self._enabled, self._saved_groups = enabled, groups
            self._working = False
            self._set_status("saved")
            self._controls()

        def confirm(choice: str | None) -> None:
            if choice == "config-enable":
                self._run(
                    lambda _: config_sync.save_preferences(directory, enabled, groups),
                    saved,
                    lane="exclusive",
                )

        if enabled and (not self._enabled or set(groups).difference(self._saved_groups)):
            title = self._text("expand" if self._enabled else "enable")
            self.app.push_screen(
                ChoiceDialog(
                    title,
                    self._text("warning"),
                    (Choice("config-enable", self._text("save"), "warning"),),
                ),
                confirm,
            )
        else:
            confirm("config-enable")

    def _preview_edit(self, *, clear: bool = False) -> None:
        row = self._current_row()
        if row is None or self._snapshot is None:
            return
        spec = config_edit.field_spec(row.key)
        if clear:
            parsed: object = None
        else:
            if not spec.editable:
                return
            if spec.kind in ("bool", "enum"):
                sel_val = self.query_one("#config-edit-select", Select).value
                if not isinstance(sel_val, str):
                    self._set_status("edit_invalid")
                    return
                raw_text = sel_val
            else:
                raw_text = self.query_one("#config-edit-input", Input).value
            try:
                parsed = config_edit.parse_input(row.key, raw_text)
            except ValueError as exc:
                self._clear_edit_preview()
                msg = (
                    f"{self._text('edit_invalid')} ({spec.hint('en')})"
                    if self._lang == "en"
                    else str(exc)
                )
                self._set_status(raw=msg, tone="status-error")
                self._controls()
                return

        targets = None if self._edit_target == _ALL_TARGETS else (self._edit_target,)
        directory = self.directory
        field_key = row.key
        self._edit_plan = None

        def work(_task: Any) -> config_edit.EditPlan:
            return config_edit.preview_edit(directory, field_key, parsed, targets)

        def done(plan: config_edit.EditPlan) -> None:
            self._edit_plan = plan
            self._working = False
            self._render_detail(reset_inputs=False)
            self._set_status("edit_noop" if plan.no_op else "edit_preview_ready")
            self._controls()
            self.call_after_refresh(self._scroll_widget_into_view, "#config-edit-preview-box")

        self._run(work, done, lane="read")

    def _apply_edit(self) -> None:
        if self._edit_plan is None or self._edit_plan.no_op:
            return
        plan, self._edit_plan = self._edit_plan, None
        directory = self.directory

        def work(_task: Any) -> config_edit.ConfigSnapshot:
            config_edit.apply_edit(plan)
            return config_edit.inspect_homes(directory, GROUPS)

        def done(snap: config_edit.ConfigSnapshot) -> None:
            self._snapshot = snap
            self._clear_edit_preview()
            self._plan = None
            self._resolutions.pop(plan.field, None)
            self._conflict_options.pop(plan.field, None)
            sync_box = self.query_one("#config-sync-preview", Static)
            if str(sync_box.content) and str(sync_box.content) != self._text("sync_preview_empty"):
                sync_box.add_class("stale")
            self._sync_target_options()
            self._rebuild_table(preserve_selection=True)
            self._render_detail()
            self._working = False
            self._set_status("edit_applied")
            self._controls()

        self._run(work, done, lane="exclusive")

    def _toggle_reveal_preset(self) -> None:
        row = self._current_row()
        if row is None or not row.sensitive:
            return
        self._revealed_field = None if self._revealed_field == row.key else row.key
        self._render_detail(reset_inputs=False)
        self._render_sync_preview()

    def _jump_next_conflict(self) -> None:
        unresolved = [f for f in self._all_conflict_fields() if f not in self._resolutions]
        if not unresolved or self._snapshot is None:
            return
        target = next((f for f in unresolved if f != self._selected_field), unresolved[0])
        table = self.query_one("#config-field-table", DataTable)
        for idx, row in enumerate(self._snapshot.fields):
            if row.key == target:
                self._selected_field = target
                self._revealed_field = None
                self._clear_edit_preview()
                table.move_cursor(row=idx, animate=False)
                self._render_detail()
                self._controls()
                break

    # ── Event handlers (all stopped to prevent bubbling to MaintenancePage) ──

    @on(DataTable.RowHighlighted, "#config-field-table")
    def _on_field_highlighted(self, event: DataTable.RowHighlighted) -> None:
        event.stop()
        if self._rebuilding_table or event.row_key is None or event.row_key.value is None:
            return
        key = str(event.row_key.value)
        if key == self._selected_field:
            return
        self._selected_field = key
        self._revealed_field = None
        self._clear_edit_preview()
        self._render_detail()
        self._controls()

    @on(DataTable.RowSelected, "#config-field-table")
    def _on_field_selected(self, event: DataTable.RowSelected) -> None:
        event.stop()
        if event.row_key is None or event.row_key.value is None:
            return
        key = str(event.row_key.value)
        if key != self._selected_field:
            self._selected_field = key
            self._revealed_field = None
            self._clear_edit_preview()
            self._render_detail()
            self._controls()

    @on(Checkbox.Changed, "MarkedCheckbox")
    def _on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        event.stop()
        cb_id = event.checkbox.id or ""
        if cb_id.startswith("config-group-"):
            had_preview = self._plan is not None or bool(self._conflict_options)
            self._clear_sync_preview()
            if not self._groups():
                self._set_status("empty_groups")
            elif had_preview:
                self._set_status("group_changed")
            else:
                self._set_status("ready")
            self._rebuild_table(preserve_selection=True)
            self._render_detail(reset_inputs=False)
            self._controls()

    @on(Select.Changed)
    def _on_select_changed(self, event: Select.Changed) -> None:
        event.stop()
        sid = event.select.id or ""
        if sid == "config-conflict-select":
            row = self._current_row()
            if row is None:
                return
            source = event.value if isinstance(event.value, str) else None
            if source == self._resolutions.get(row.key):
                return
            if source is None:
                self._resolutions.pop(row.key, None)
            else:
                self._resolutions[row.key] = source
            self._plan = None
            sync_box = self.query_one("#config-sync-preview", Static)
            if str(sync_box.content) and str(sync_box.content) != self._text("sync_preview_empty"):
                sync_box.add_class("stale")
            self._rebuild_table(preserve_selection=True)
            self._render_detail(reset_inputs=False)
            self._set_status("refresh_needed")
            self._controls()
        elif sid == "config-edit-target":
            if isinstance(event.value, str) and event.value != self._edit_target:
                self._edit_target = event.value
                had_edit = self._edit_plan is not None
                self._clear_edit_preview()
                self._render_detail(reset_inputs=True)
                if had_edit:
                    self._set_status("edit_stale")
                self._controls()
        elif sid == "config-edit-select":
            if self._syncing_editor:
                return
            if self._edit_plan is not None:
                self._clear_edit_preview()
                self._set_status("edit_stale")
                self._controls()

    @on(Input.Changed, "#config-edit-input")
    def _on_edit_input_changed(self, event: Input.Changed) -> None:
        event.stop()
        if self._syncing_editor:
            return
        if self._edit_plan is not None:
            self._clear_edit_preview()
            self._set_status("edit_stale")
            self._controls()

    @on(Input.Submitted, "#config-edit-input")
    def _on_edit_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        if not self._working:
            self._preview_edit(clear=False)

    @on(Button.Pressed)
    def _on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if self._working:
            return
        actions: dict[str, Callable[[], None]] = {
            "config-refresh": self.refresh_snapshot,
            "config-preview": self._preview_sync,
            "config-apply": self._apply_sync,
            "config-save": self._save_preferences,
            "config-reveal-preset": self._toggle_reveal_preset,
            "config-next-conflict": self._jump_next_conflict,
            "config-edit-preview": lambda: self._preview_edit(clear=False),
            "config-edit-apply": self._apply_edit,
            "config-edit-clear": lambda: self._preview_edit(clear=True),
        }
        handler = actions.get(event.button.id or "")
        if handler is not None:
            handler()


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
