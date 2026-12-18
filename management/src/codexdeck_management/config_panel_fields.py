"""Field selection, conflict ranking and value previews."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from codexdeck.presentation.tui.theme import state_colors
from codexdeck.utils import operator_text
from textual.css.query import NoMatches
from textual.widgets import DataTable, Select, Static

from codex_auto import config_edit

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
