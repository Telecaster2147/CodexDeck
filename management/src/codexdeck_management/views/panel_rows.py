"""F2 table projection for rotation order, group membership and visibility."""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING

from rich.cells import cell_len
from rich.text import Text
from textual.widgets import Button

if TYPE_CHECKING:
    from codex_auto.quota_view import QuotaRow

    from ..panel import QuotaPage


class QuotaRows:
    def __init__(self, page: QuotaPage) -> None:
        self.page = page
        self._expanded = True
        self._visible: tuple[tuple[str, str], ...] = ()
        self._layout_key: tuple[int, str] | None = None
        self._columns: tuple[tuple[str, str, int], ...] = ()
        self._memberships: dict[str, list[str]] = {}
        self._displayed_cells: dict[str, tuple[Text, ...]] = {}

    def selected_name(self) -> str | None:
        index = self.page._table.cursor_row
        return self._visible[index][0] if 0 <= index < len(self._visible) else None

    def sync_columns(self, width: int) -> None:
        if self._layout_key != (width, self.page._lang()):
            self.render(width)

    def toggle_outsiders(self) -> None:
        page = self.page
        if page.query_one("#quota-outsiders", Button).display:
            self._expanded = not self._expanded
            self.render()
            page._show_detail()
            page._update_controls()

    def _sync_fold_button(self, count: int) -> None:
        page = self.page
        button = page.query_one("#quota-outsiders", Button)
        if not count and button.has_focus:
            page._table.focus()
        button.display = bool(count)
        if count:
            arrow = "▾" if self._expanded else "▸"
            label = (
                f"{arrow} Other Homes ({count}) o"
                if page._en()
                else f"{arrow} 其他 Home ({count}) o"
            )
            if str(button.label) != label:
                button.label = label

    def _table_columns(
        self, width: int, *, label_width: int, show_groups: bool,
    ) -> tuple[tuple[str, str, int], ...]:
        page = self.page
        table_avail, track, show_bars = page._layout_metrics(width)
        en = page._en()
        num_cols = 5 if show_groups else 4
        pad_total = num_cols * 2 + (label_width + 2 if label_width else 0)
        budget = max(20, table_avail - pad_total)

        if show_bars:
            bar_col = track + 5
            min_other = 24 if show_groups else 18
            while track > 4 and budget - 2 * bar_col < min_other:
                track -= 1
                bar_col = track + 5
            if budget - 2 * bar_col < (18 if show_groups else 14):
                show_bars = False
                track = 0
                short = week = 5
            else:
                short = week = bar_col
        else:
            short = week = 5 if width < 60 else 6

        page._track_width = track
        page._show_bars = show_bars
        remaining = max(12, budget - short - week)
        # Use the table's share after the detail pane, row labels and meters.
        # A pre-upgrade cache should not consume an entire empty column.
        spare = remaining - (22 if show_groups else 16) - 2
        plan = 0
        if width >= 70 and spare >= 8 and any(row.plan_type for row in page._rows.values()):
            plan = min(12, spare)
            remaining -= plan + 2
        if show_groups:
            group_width = max(6, min(14, remaining // 4))
            rest = max(8, remaining - group_width)
            status_cap = 10 if rest < 26 else (12 if en else 10)
            status = max(6, min(status_cap, rest // 2))
            name = max(6, min(22, rest - status))
            status = max(6, rest - name)
        else:
            group_width = 0
            status_cap = 10 if remaining < 30 else (13 if en else 11)
            status = max(6, min(status_cap, remaining // 2))
            name = max(6, min(26, remaining - status))
            status = max(6, remaining - name)

        short_label = "5h" if short < 7 else ("5h Left" if en else "5h 剩余")
        week_label = (
            ("Week" if en else "周")
            if week < 7
            else ("Week" if en and week < 9 else ("Week Left" if en else "周剩余"))
        )
        columns = (
            ("name", "Home", name),
            ("status", "Status" if en else "状态", status),
            ("short", short_label, short),
            ("week", week_label, week),
        )
        if plan:
            columns = (columns[0], ("plan", "Plan" if en else "套餐", plan), *columns[1:])
        if show_groups:
            columns += (("groups", "Groups" if en else "所属组", group_width),)
        return columns

    def _cells(self, row: QuotaRow) -> tuple[Text, ...]:
        cells = self.page._cells(row)
        if self._columns[1][0] == "plan":
            cells = (cells[0], self.page._plan_text(row), *cells[1:])
        elif row.plan_type and self._layout_key and self._layout_key[0] >= 60:
            badge = self.page._plan_text(row)
            if cells[0].cell_len + 1 + badge.cell_len <= self._columns[0][2]:
                cells[0].append(" ").append_text(badge)
        if self._columns and self._columns[-1][0] == "groups":
            names = ", ".join(self._memberships.get(row.name, ())) or "—"
            return (*cells, Text(names, overflow="ellipsis", no_wrap=True))
        return cells

    def update(self, row: QuotaRow) -> None:
        previous = self._displayed_cells.get(row.name)
        if previous is None:
            return
        cells = self._cells(row)
        if previous == cells and all(a.style == b.style for a, b in zip(previous, cells)):
            return
        for (column, _, _), cell in zip(self._columns, cells):
            self.page._table.update_cell(row.name, column, cell)
        self._displayed_cells[row.name] = cells

    def render(self, width: int | None = None) -> None:
        page = self.page
        table = page._table
        selected = self.selected_name()
        cursor = table.cursor_row
        view = page._view
        show_groups = view is not None and view.group is None
        group = view.group if view is not None and not view.issue else None
        labels: dict[str, str] = {}
        outside: tuple[str, ...] = ()
        label_width = 0
        if group is not None:
            labels = {name: str(i) for i, name in enumerate(page._groups.get(group, ()), 1)}
            outside = tuple(name for name, row in page._rows.items() if not row.in_scope)
            outside_label = "Other" if page._en() else "其他"
            label_width = max(len(str(len(labels))), cell_len(outside_label) if outside else 0)
            if self._expanded:
                labels.update(dict.fromkeys(outside, outside_label))
        self._sync_fold_button(len(outside))

        visible = tuple(
            (name, labels.get(name, "")) for name, row in page._rows.items()
            if group is None or row.in_scope or self._expanded
        )
        memberships: dict[str, list[str]] = defaultdict(list)
        if show_groups:
            for group_name, members in sorted(page._groups.items()):
                for name in members:
                    memberships[name].append(group_name)
        self._memberships = memberships
        width = page._width() if width is None else width
        self._layout_key = (width, page._lang())
        columns = self._table_columns(width, label_width=label_width, show_groups=show_groups)
        columns_changed = self._columns != columns
        if not columns_changed and self._visible == visible:
            for name, _ in visible:
                self.update(page._rows[name])
            return

        table.clear(columns=columns_changed)
        self._displayed_cells.clear()
        self._columns = columns
        self._visible = visible
        if columns_changed:
            for key, label, size in columns:
                table.add_column(label, key=key, width=size)
        for name, label in visible:
            row = page._rows[name]
            cells = self._cells(row)
            row_label = None
            if label_width:
                style = "dim"
                padding = label_width - cell_len(label)
                row_label = Text(f"{' ' * padding}{label}", style=style)
            table.add_row(*cells, key=name, label=row_label)
            self._displayed_cells[name] = cells
        if visible:
            names = [name for name, _ in visible]
            index = names.index(selected) if selected in names else min(cursor, len(names) - 1)
            table.move_cursor(row=index, animate=False)
