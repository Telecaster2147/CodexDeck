"""Field selection, conflict ranking and value previews."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from codexdeck.presentation.tui.theme import state_colors
from codexdeck.utils import operator_text
from textual.css.query import NoMatches
from textual.widgets import Button, DataTable, Input, Select, Static

from codex_auto import config_edit
from codex_auto.config_model_capabilities import persistent_available
from codex_auto.homes import home_path

from . import config_panel_view as view

_ALL_TARGETS = "__all__"


_STATUS_PRIORITY = {"conflict": 0, "partial": 1, "same": 2, "unset": 3}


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


class ConfigFieldsMixin:
    """Field selection, conflict ranking and value previews."""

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

    def _visible_fields_with_note(self) -> tuple[tuple[config_edit.FieldRow, ...], bool]:
        if self._snapshot is None:
            return (), False
        active = set(self._groups())
        if not active:
            return (), False
        in_scope = [row for row in self._snapshot.fields if row.group in active]
        configured = [row for row in in_scope if row.status != "unset"]
        if self._show_unset:
            selected_rows = in_scope
            used_fallback = False
        elif configured:
            selected_rows = configured
            used_fallback = False
        else:
            selected_rows = in_scope
            used_fallback = bool(in_scope)
        ordered = tuple(
            row
            for _, row in sorted(
                enumerate(selected_rows),
                key=lambda item: (_STATUS_PRIORITY.get(item[1].status, 9), item[0]),
            )
        )
        return ordered, used_fallback

    def _visible_fields(self) -> tuple[config_edit.FieldRow, ...]:
        return self._visible_fields_with_note()[0]

    def _rebuild_table(self, *, preserve_selection: bool) -> None:
        table = self.query_one("#config-field-table", DataTable)
        title = self.query_one("#config-list-title", Static)
        unset_note = self.query_one("#config-unset-note", Static)
        rows, used_fallback = self._visible_fields_with_note()
        title.update(self._text("list_title").format(count=len(rows)))
        unset_note.update(self._text("all_unset_note") if used_fallback else "")
        unset_note.display = used_fallback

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
                label = view.field_display_name(row, self._lang)
                table.add_row(
                    operator_text(label, max_cells=w_field),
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
        if self._selected_field != prev_key:
            self._revealed_field = None
            if self._edit_plan is not None:
                self._clear_edit_preview()
                self._set_status("edit_stale")

    def _is_field_conflicted(self, row: config_edit.FieldRow) -> bool:
        return row.status == "conflict" or row.key in self._conflict_options

    def _has_source_sync(self, row: config_edit.FieldRow) -> bool:
        return self._is_field_conflicted(row) or row.status == "partial"

    def _selected_source_for(self, key: str) -> str | None:
        return self._source_picks.get(key) or self._resolutions.get(key)

    def _all_conflict_fields(self) -> list[str]:
        active = set(self._groups())
        fields: list[str] = [
            f for f in self._conflict_options if config_edit.field_spec(f).group in active
        ]
        for row in self._visible_fields():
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
        selected_source = self._selected_source_for(row.key)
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

        # Section 2: Conflict / source-sync resolution (shown for conflict OR partial)
        if self._has_source_sync(row):
            conflict_sec.display = True
            self.query_one("#config-conflict-title", Static).update(
                self._text("conflict_title" if self._is_field_conflicted(row) else "sync_source_title")
            )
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

        # Section 3: Direct Editor / Sync & Clear
        spec = config_edit.field_spec(row.key)
        self.query_one("#config-edit-title", Static).update(
            self._text("edit_title" if spec.editable else "edit_title_sync_only")
        )
        edit_hint = self.query_one("#config-edit-hint", Static)
        edit_preview_btn = self.query_one("#config-edit-preview", Button)

        if reset_inputs or "persistent" not in spec.choices:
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
                persistent_filtered = False
                if "persistent" in choices and self._snapshot is not None:
                    homes = (self._snapshot.homes if self._edit_target == _ALL_TARGETS
                             else (self._edit_target,))
                    if not all(persistent_available(home_path(home), row.key) for home in homes):
                        choices = tuple(choice for choice in choices if choice != "persistent")
                        persistent_filtered = True
                if "persistent" in spec.choices:
                    hint_text = ", ".join(choices)
                    if persistent_filtered:
                        hint_text = f"{hint_text} · {self._text('persistent_hidden_note')}"
                    self.query_one("#config-edit-hint", Static).update(hint_text)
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
                    edit_input.placeholder = self._text("edit_input_placeholder")
        finally:
            self._syncing_editor = False

    def _render_sync_preview(self) -> None:
        if not self.is_mounted:
            return
        widget = self.query_one("#config-sync-preview", Static)
        if self._plan is None:
            current = str(widget.content)
            empty_texts = {
                view.config_text("zh", "sync_preview_empty"),
                view.config_text("en", "sync_preview_empty"),
            }
            if not current or current in empty_texts:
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
        self._source_picks.clear()
        widget = self.query_one("#config-sync-preview", Static)
        widget.update(self._text("sync_preview_empty"))
        widget.remove_class("stale")

    def _clear_edit_preview(self) -> None:
        self._edit_plan = None
        box = self.query_one("#config-edit-preview-box", Static)
        box.update("")
        box.display = False
