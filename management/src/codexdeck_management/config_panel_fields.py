"""Field selection, conflict ranking and value previews."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from codexdeck.presentation.tui.theme import state_colors
from codexdeck.utils import operator_text
from textual.css.query import NoMatches
from textual.widgets import Select

from codex_auto import config_edit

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
