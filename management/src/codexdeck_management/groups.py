"""Edit and select rotation groups without overwriting a concurrently edited group."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from rich.segment import Segment
from rich.style import Style
from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.strip import Strip
from textual.widgets import Button, Checkbox, Input, OptionList, Select, SelectionList, Static
from textual.widgets.option_list import Option, OptionDoesNotExist

from codex_auto.group_sort import sort_members
from codex_auto.homes import HOME_NAME, list_homes
from codex_auto.plans import plan_label
from codex_auto.quota_view import QuotaRow, QuotaView, read_quota
from codex_auto.rotation import RotationState

from .homes import HomeRef, home_ref, verify_home
from .panel_common import MarkedCheckbox, QuotaDialog, resolve_dialog_colors
from .panel_data import percent, quota_style, window_total


@dataclass(frozen=True)
class GroupValue:
    members: tuple[str, ...]
    auto_join: bool


@dataclass(frozen=True)
class GroupEdit:
    name: str
    expected: GroupValue | None
    value: GroupValue | None
    targets: tuple[HomeRef, ...] = ()


@dataclass(frozen=True)
class GroupChoice:
    expected: str | None
    name: str | None
    group: GroupValue | None


@dataclass(frozen=True)
class GroupNameChange:
    source: str
    name: str
    expected: GroupValue
    copy: bool


class GroupConflict(ValueError):
    def __init__(self, current: GroupValue | None) -> None:
        super().__init__("此组已在其他窗口更改")
        self.current = current


def group_value(state: RotationState, name: str) -> GroupValue | None:
    members = state.groups.get(name)
    return GroupValue(tuple(members), name in state.auto_join) if members else None


def describe_group(value: GroupValue | None, lang: str = "zh") -> str:
    en = lang == "en"
    if value is None:
        return "Group does not exist" if en else "该组不存在"
    if en:
        automatic = "On" if value.auto_join else "Off"
        return f"{' → '.join(value.members)} · Auto-join {automatic}"
    automatic = "开" if value.auto_join else "关"
    return f"{' → '.join(value.members)} · 自动加入 {automatic}"


def apply_group(directory: Path, edit: GroupEdit, *, en: bool = False) -> str | GroupConflict:
    if not HOME_NAME.fullmatch(edit.name):
        raise ValueError(
            "Group name must be 1-48 ASCII letters, digits, underscores, or hyphens"
            if en else "组名须为 1–48 位英文字母、数字、下划线或短横线"
        )
    state = RotationState(directory)
    try:
        with state.edit():
            current = group_value(state, edit.name)
            if current != edit.expected:
                raise GroupConflict(current)
            if edit.value is None:
                if current is None:
                    raise ValueError("Group no longer exists" if en else "该组已不存在")
                del state.groups[edit.name]
                state.auto_join.discard(edit.name)
            else:
                if (
                    not edit.value.members
                    or len(set(edit.value.members)) != len(edit.value.members)
                    or tuple(ref.name for ref in edit.targets) != edit.value.members
                ):
                    raise ValueError(
                        "Select valid, distinct Homes" if en else "请选择有效且互不重复的 Home"
                    )
                for target in edit.targets:
                    verify_home(target)
                state.groups[edit.name] = list(edit.value.members)
                if edit.value.auto_join:
                    state.auto_join.add(edit.name)
                else:
                    state.auto_join.discard(edit.name)
    except GroupConflict as conflict:
        return conflict
    value = None if edit.value is None else group_value(RotationState(directory), edit.name)
    if value != edit.value:
        raise ValueError(
            "Saved rotation group changed. Reload and verify."
            if en else "刚保存的轮换组已变更，请重新读取"
        )
    if en:
        return f"{'Deleted group' if edit.value is None else 'Saved group'} · {edit.name}"
    return f"{'已删除组' if edit.value is None else '已保存组'} · {edit.name}"


def choose_group(directory: Path, choice: GroupChoice, *, en: bool = False) -> str:
    state = RotationState(directory)
    with state.edit():
        if (
            state.selected != choice.expected
            or (choice.name is not None and (
                choice.group is None or group_value(state, choice.name) != choice.group
            ))
        ):
            raise ValueError(
                "Rotation groups changed in another window. Review and select again."
                if en else "轮换组已在其他窗口更改，请重新查看后选择"
            )
        state.selected = choice.name
    if en:
        return f"Selected group · {choice.name}" if choice.name else "Cleared group selection"
    return f"已选择组 · {choice.name}" if choice.name else "已取消选组"


def group_choice(state: RotationState, name: str | None) -> GroupChoice:
    value = group_value(state, name) if name is not None else None
    if name is not None and value is None:
        raise ValueError("找不到该轮换组")
    return GroupChoice(state.selected, name, value)


def apply_group_name_change(directory: Path, change: GroupNameChange, *, en: bool = False) -> str:
    if not HOME_NAME.fullmatch(change.name):
        raise ValueError(
            "Group name must be 1-48 ASCII letters, digits, underscores, or hyphens"
            if en else "组名须为 1–48 位英文字母、数字、下划线或短横线"
        )
    state = RotationState(directory)
    with state.edit():
        if group_value(state, change.source) != change.expected:
            raise ValueError(
                "Source group changed in another window. Reopen and try again."
                if en else "原组已在其他窗口更改，请重新打开后操作"
            )
        if change.name in state.groups:
            raise ValueError("Group name already exists" if en else "该组名已存在")
        state.groups[change.name] = list(change.expected.members)
        if change.expected.auto_join:
            state.auto_join.add(change.name)
        if not change.copy:
            del state.groups[change.source]
            state.auto_join.discard(change.source)
            if state.selected == change.source:
                state.selected = change.name
    if en:
        return f"{'Duplicated group' if change.copy else 'Renamed group'} · {change.source} → {change.name}"
    return f"{'已复制组' if change.copy else '已重命名组'} · {change.source} → {change.name}"


class GroupPicker(QuotaDialog):
    def __init__(
        self, state: RotationState, override: str | None,
        *, summaries: Mapping[str, QuotaView] | None = None,
    ) -> None:
        super().__init__(autofocus="#quota-group-list")
        self.state = state
        self.names = (None, *sorted(state.groups))
        self.override = override
        self.effective = state.selected if override is None else override or None
        self.summaries = summaries if summaries is not None else {}

    def _quota_token_style(self, colors: Mapping[str, str], token: str) -> str:
        return {
            "green": colors["success"],
            "yellow": colors["warning"],
            "red": colors["error"],
            "dim": "dim",
        }.get(token, token)

    def _option(self, name: str | None, en: bool) -> Option:
        colors = resolve_dialog_colors(self)
        primary = colors["primary"] or "bold"
        prompt = Text()
        is_current = name == self.effective
        if is_current:
            prompt.append("★ ", style=f"bold {primary}" if primary != "bold" else "bold")
            prompt.append("Current" if en else "当前", style=primary)
            prompt.append(" · ", style="dim")
        title = name or ("No group · All Homes" if en else "未选组 · 全部 Home")
        prompt.append(title, style="bold" if is_current else "")
        summary = self.summaries.get(name or "")
        if name is not None:
            count = len(self.state.groups[name])
            prompt.append(" · ", style="dim")
            prompt.append(f"{count} Homes" if en else f"{count} 个 Home", style="dim")
        if summary is not None:
            total = summary.short.total
            ready_token = (
                "red" if summary.available_count == 0
                else "yellow" if summary.available_count < total
                else "green"
            )
            prompt.append(" · ", style="dim")
            prompt.append(
                f"{summary.available_count} {'ready' if en else '可用'}",
                style=self._quota_token_style(colors, ready_token),
            )
            prompt.append(" · ", style="dim")
            prompt.append(
                window_total("5h", summary.short, False, "en" if en else "zh"),
                style=self._quota_token_style(colors, quota_style(summary.short.remaining)),
            )
            prompt.append(" · ", style="dim")
            prompt.append(
                window_total("Week" if en else "周", summary.week, False, "en" if en else "zh"),
                style=self._quota_token_style(colors, quota_style(summary.week.remaining)),
            )
        elif name is not None:
            prompt.append(
                " · Ready — · 5h — · Week —" if en else " · 可用 — · 5h — · 周 —",
                style="dim",
            )
        return Option(prompt, id=f"group-{name}" if name is not None else "all")

    def compose(self) -> ComposeResult:
        en = self._lang() == "en"
        with Vertical(classes="quota-dialog-card"):
            yield Static(
                "Rotation Groups · Enter focuses choice" if en else "轮换组 · Enter 聚焦选组按钮",
                classes="quota-dialog-title",
            )
            with VerticalScroll(classes="quota-dialog-body"):
                if self.override is not None:
                    if en:
                        override_label = self.override or "All Homes"
                        yield Static(Text(f"Env override · {override_label}"))
                    else:
                        yield Static(Text(f"环境覆盖 · {self.override or '统计全部 Home'}"))
                if self.state.selected is not None and self.state.selected not in self.state.groups:
                    msg = (
                        f"Saved group missing · {self.state.selected}"
                        if en
                        else f"已保存的组不存在 · {self.state.selected}"
                    )
                    yield Static(Text(msg))
                yield OptionList(*(self._option(name, en) for name in self.names), id="quota-group-list")
                yield Static(id="quota-group-preview", classes="quota-dialog-detail")
            with Vertical(classes="quota-dialog-footer"):
                with Horizontal(classes="quota-dialog-actions"):
                    label = "Enable" if en else "启用"
                    if self.override is not None:
                        label = "Save choice" if en else "保存选择"
                    yield Button(label, id="quota-group-choose", variant="primary")
                    yield Button("Edit" if en else "编辑", id="quota-group-edit")
                    yield Button("New" if en else "新建", id="quota-group-new")
                    yield Button("Back Esc" if en else "返回 Esc", id="quota-cancel")
                with Horizontal(classes="quota-dialog-actions"):
                    yield Button("Rename" if en else "重命名", id="quota-group-rename")
                    yield Button("Duplicate" if en else "复制", id="quota-group-copy")
                    yield Button("Delete" if en else "删除", id="quota-group-delete", variant="error")

    def on_mount(self) -> None:
        super().on_mount()
        index = self.names.index(self.effective) if self.effective in self.names else 0
        self.query_one(OptionList).highlighted = index
        self._preview(index)

    def _preview(self, index: int) -> None:
        name = self.names[index]
        en = self._lang() == "en"
        preview = self.query_one("#quota-group-preview", Static)
        value = group_value(self.state, name) if name else None
        if value is not None:
            colors = resolve_dialog_colors(self)
            out = Text()
            out.append("Members · " if en else "成员 · ", style="dim")
            for idx, member in enumerate(value.members):
                if idx:
                    out.append(" → ", style="dim")
                out.append(member, style="bold")
            out.append(" · ", style="dim")
            out.append("Auto-join " if en else "自动加入 ", style="dim")
            if en:
                out.append("On" if value.auto_join else "Off",
                           style=colors["success"] if value.auto_join else "dim")
            else:
                out.append("开" if value.auto_join else "关",
                           style=colors["success"] if value.auto_join else "dim")
            preview.update(out)
        else:
            preview.update("")
        if self.override is None:
            self.query_one("#quota-group-choose", Button).label = (
                ("Enable" if en else "启用") if name else ("Clear group" if en else "取消选组")
            )
        for action in ("edit", "rename", "copy", "delete"):
            self.query_one(f"#quota-group-{action}", Button).disabled = name is None

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        self._preview(event.option_index)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.query_one("#quota-group-choose", Button).focus()

    def _open_name_dialog(self, name: str, value: GroupValue, *, copy: bool) -> None:
        def done(change: GroupNameChange | None) -> None:
            if change is not None:
                self.dismiss(change)

        self.app.push_screen(GroupNameDialog(name, value, self.state.groups, copy=copy), done)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button = event.button.id
        index = self.query_one(OptionList).highlighted
        name = self.names[index] if index is not None else None
        if button == "quota-group-choose" and index is not None:
            self.dismiss(group_choice(self.state, name))
        elif button == "quota-group-new":
            self.dismiss((None, self.state))
        elif button == "quota-cancel":
            self.dismiss(None)
        elif name is not None:
            value = group_value(self.state, name)
            if button == "quota-group-edit":
                self.dismiss((name, self.state))
            elif button == "quota-group-delete":
                self.dismiss(GroupEdit(name, value, None))
            elif value is not None and button in {"quota-group-rename", "quota-group-copy"}:
                self._open_name_dialog(name, value, copy=button == "quota-group-copy")


class GroupNameDialog(QuotaDialog):
    def __init__(
        self, source: str, expected: GroupValue, groups: Mapping[str, list[str]], *, copy: bool,
    ) -> None:
        super().__init__(autofocus="#quota-group-new-name")
        self.source = source
        self.expected = expected
        self.names = frozenset(groups)
        self.copy = copy

    def compose(self) -> ComposeResult:
        en = self._lang() == "en"
        if self.copy:
            title = "Duplicate group" if en else "复制组"
        else:
            title = "Rename group" if en else "重命名组"
        with Vertical(classes="quota-dialog-card"):
            yield Static(Text(f"{title} · {self.source}"), classes="quota-dialog-title")
            with VerticalScroll(classes="quota-dialog-body"):
                yield Input(
                    placeholder="New group name" if en else "新组名",
                    max_length=48, compact=True, id="quota-group-new-name",
                )
                yield Static(id="quota-edit-status")
            with Vertical(classes="quota-dialog-footer"):
                with Horizontal(classes="quota-dialog-actions"):
                    yield Button("Save" if en else "保存", id="quota-group-name-save", variant="primary")
                    yield Button("Back Esc" if en else "返回 Esc", id="quota-cancel")

    def _submit(self, name: str) -> None:
        name = name.strip()
        en = self._lang() == "en"
        error = ""
        if not HOME_NAME.fullmatch(name):
            error = (
                "Use 1–48 ASCII letters, digits, underscores or hyphens. Start with a letter or digit."
                if en else "请输入 1–48 位英文字母、数字、下划线或短横线，以字母或数字开头"
            )
        elif name in self.names:
            error = "Group name already exists" if en else "该组名已存在"
        if error:
            self.query_one("#quota-edit-status", Static).update(Text(error))
        else:
            self.dismiss(GroupNameChange(self.source, name, self.expected, self.copy))

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self._submit(event.value)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "quota-group-name-save":
            self._submit(self.query_one(Input).value)
        elif event.button.id == "quota-cancel":
            self.dismiss(None)


_SORT_LABELS = (
    ("w-", "周剩余 高→低", "Week left: High → Low"),
    ("w+", "周剩余 低→高", "Week left: Low → High"),
    ("h-", "5h 剩余 高→低", "5h left: High → Low"),
    ("h+", "5h 剩余 低→高", "5h left: Low → High"),
    ("r+", "周重置 最早优先", "Week reset: Soonest"),
    ("r-", "周重置 最晚优先", "Week reset: Latest"),
)


class MarkedSelectionList(SelectionList[str]):
    """Render clean [ ] / [x] markers instead of Textual's default ▐X▌ toggle block."""

    def on_focus(self) -> None:
        if self.highlighted is None and self.option_count:
            self.action_first()

    def _get_left_gutter_width(self) -> int:
        return 4

    def render_line(self, y: int) -> Strip:
        line = OptionList.render_line(self, y)
        _, scroll_y = self.scroll_offset
        selection_index = scroll_y + y
        try:
            selection = self.get_option_at_index(selection_index)
        except OptionDoesNotExist:
            return line
        checked = selection.value in self._selected
        component_style = "selection-list--button"
        if checked:
            component_style += "-selected"
        if self.highlighted == selection_index:
            component_style += "-highlighted"
        underlying_style = next(iter(line)).style or self.rich_style
        assert underlying_style is not None
        button_style = self.get_component_rich_style(component_style) + Style(
            meta={"option": selection_index},
        )
        marker = "[x]" if checked else "[ ]"
        return Strip([
            Segment(marker, style=button_style),
            Segment(" ", style=underlying_style),
            *line,
        ])


class PositionDialog(QuotaDialog):
    def __init__(self, member: str, position: int, count: int) -> None:
        super().__init__(autofocus="#quota-position")
        self.member = member
        self.position = position
        self.count = count

    def compose(self) -> ComposeResult:
        en = self._lang() == "en"
        with Vertical(classes="quota-dialog-card"):
            yield Static("Move to position" if en else "指定顺位", classes="quota-dialog-title")
            current = "Current position" if en else "当前顺位"
            yield Static(Text(f"{self.member} · {current} {self.position}/{self.count}"),
                         classes="quota-dialog-detail")
            label = "New position" if en else "目标顺位"
            yield Input(placeholder=f"{label} (1–{self.count})", compact=True, id="quota-position")
            yield Static("", id="quota-edit-status")
            with Horizontal(classes="quota-dialog-actions"):
                yield Button("Move" if en else "移动", id="quota-move", variant="primary")
                yield Button("Back Esc" if en else "返回 Esc", id="quota-cancel")

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self._move()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "quota-move":
            self._move()
        else:
            self.dismiss(None)

    def _move(self) -> None:
        field = self.query_one("#quota-position", Input)
        value = field.value.strip().lstrip("0")
        if value.isdecimal() and len(value) <= len(str(self.count)) and 1 <= int(value) <= self.count:
            self.dismiss(int(value) - 1)
            return
        message = (f"Enter a position from 1 to {self.count}" if self._lang() == "en"
                   else f"请输入 1 到 {self.count} 之间的整数")
        self.query_one("#quota-edit-status", Static).update(message)
        field.focus()


class GroupEditor(QuotaDialog):
    def __init__(self, name: str | None, state: RotationState) -> None:
        super().__init__(autofocus="#quota-group-members" if name else "#quota-group-name")
        self.group_name = name
        self.state = state
        existing = group_value(state, name) if name else None
        self.members = list(existing.members) if existing else []
        self.automatic = existing.auto_join if existing else False
        self.history: list[tuple[list[str], bool]] = []
        self.refs = {}
        for home in list_homes():
            try:
                self.refs[home] = home_ref(home)
            except (OSError, ValueError):
                continue
        self._quota_rows: dict[str, QuotaRow] = {}
        try:
            view = read_quota(state=state)
            self._quota_rows = {row.name: row for row in view.rows}
        except (OSError, ValueError, RuntimeError):
            pass

    def compose(self) -> ComposeResult:
        en = self._lang() == "en"
        title = (
            (f"Edit Group · {self.group_name}" if self.group_name else "New Rotation Group")
            if en
            else (f"编辑轮换组 · {self.group_name}" if self.group_name else "新建轮换组")
        )
        with Vertical(classes="quota-dialog-card quota-group-editor"):
            yield Static(Text(title), classes="quota-dialog-title")
            with VerticalScroll(classes="quota-dialog-body"):
                yield Static(
                    "Tab / Shift+Tab focus · Space mark · Enter button" if en
                    else "Tab / Shift+Tab 切换 · 空格勾选 · Enter 按按钮",
                )
                if not self.group_name:
                    yield Input(
                        placeholder="Group name" if en else "组名",
                        max_length=48,
                        compact=True,
                        id="quota-group-name",
                    )
                with Horizontal(id="quota-group-columns"):
                    with Vertical(classes="quota-group-column"):
                        yield Static("In group · order" if en else "组内 · 轮换顺序")
                        yield MarkedSelectionList(id="quota-group-members")
                    with Vertical(classes="quota-group-column"):
                        yield Static("Available" if en else "未加入")
                        yield MarkedSelectionList(id="quota-group-unjoined")
                with Horizontal(classes="quota-dialog-actions"):
                    yield Button("Add" if en else "加入", id="quota-add")
                    yield Button("Remove" if en else "移除", id="quota-remove")
                    yield Button("Move to" if en else "指定顺位", id="quota-set-position")
                    yield Button("Undo" if en else "撤销", id="quota-undo", disabled=True)
                sort_options = [(english if en else zh, mode) for mode, zh, english in _SORT_LABELS]
                with Horizontal(id="quota-sort", classes="quota-dialog-actions"):
                    yield Select(
                        sort_options,
                        value="w-",
                        allow_blank=False,
                        compact=True,
                        id="quota-sort-mode",
                    )
                    yield Button("Apply Sort" if en else "应用排序", id="quota-sort-apply")
                yield MarkedCheckbox(
                    "Auto-join new Homes" if en else "自动加入新 Home",
                    value=self.automatic,
                    id="quota-auto-join",
                )
                yield Static("", id="quota-edit-status")
            with Vertical(classes="quota-dialog-footer"):
                with Horizontal(classes="quota-dialog-actions"):
                    yield Button("Save" if en else "保存", id="quota-group-save", variant="primary")
                    yield Button("Back Esc" if en else "返回 Esc", id="quota-cancel")
                    if self.group_name:
                        yield Button("Delete" if en else "删除组", id="quota-group-delete", variant="error")

    def on_mount(self) -> None:
        super().on_mount()
        self._display_members()
        self._sync_undo()

    def _sync_undo(self) -> None:
        self.query_one("#quota-undo", Button).disabled = not self.history

    def _append_quota_hint(self, text: Text, name: str, *, en: bool, colors: Mapping[str, str]) -> None:
        row = self._quota_rows.get(name)
        if row is None:
            return
        short = row.previous_short if row.stale and row.short is None else row.short
        week = row.previous_week if row.stale and row.week is None else row.week
        if row.plan_type:
            plan = ("~" if row.stale else "") + plan_label(row.plan_type, en=en)
            text.append("  " + plan, style="dim")
        if short is None and week is None and False not in (row.short_applicable, row.week_applicable):
            return
        absent = "N/A" if en else "不适用"
        short_stale = row.short is None
        week_stale = row.week is None
        style_map = {
            "green": colors["success"],
            "yellow": colors["warning"],
            "red": colors["error"],
            "dim": "dim",
        }
        text.append("  ", style="dim")
        text.append(
            "5h " + (absent if row.short_applicable is False else percent(short, stale=short_stale)),
            style=style_map.get(quota_style(short, stale=short_stale), "dim"),
        )
        text.append(" · ", style="dim")
        text.append(
            ("W " if en else "周 ") + (absent if row.week_applicable is False else percent(week, stale=week_stale)),
            style=style_map.get(quota_style(week, stale=week_stale), "dim"),
        )

    def _display_members(self, highlight: int | None = None) -> None:
        en = self._lang() == "en"
        colors = resolve_dialog_colors(self)
        missing = " · missing dir" if en else " · 目录缺失"
        joined = self.query_one("#quota-group-members", SelectionList)
        others = self.query_one("#quota-group-unjoined", SelectionList)
        member_options = []
        for i, name in enumerate(self.members, 1):
            label = Text()
            label.append(f"{i}. ", style="dim")
            if name in self.refs:
                label.append(name)
                self._append_quota_hint(label, name, en=en, colors=colors)
            else:
                label.append(name, style=colors["error"])
                label.append(missing, style=colors["error"])
            member_options.append((label, name))
        unjoined_options = []
        for name in self.refs:
            if name in self.members:
                continue
            label = Text(name)
            self._append_quota_hint(label, name, en=en, colors=colors)
            unjoined_options.append((label, name))
        joined.clear_options().add_options(member_options)
        others.clear_options().add_options(unjoined_options)
        if highlight is not None and self.members:
            joined.highlighted = min(highlight, len(self.members) - 1)

    def _update(self, members: list[str], highlight: int | None = None) -> None:
        if self.members == members:
            return
        self.history.append((self.members, self.automatic))
        self.members = members
        self._display_members(highlight)
        self._sync_undo()
        self.query_one("#quota-edit-status", Static).update("")

    def _choose_position(self, joined: SelectionList) -> None:
        index = self.members.index(joined.selected[0]) if joined.selected else joined.highlighted
        if index is None or len(joined.selected) > 1:
            raise ValueError("Select one group member" if self._lang() == "en" else "请选择一个组内成员")

        def move(target: int | None) -> None:
            if target is None:
                return
            result = self.members.copy()
            result.insert(target, result.pop(index))
            self._update(result, target)
            joined.highlighted = target
            joined.focus()

        self.app.push_screen(PositionDialog(self.members[index], index + 1, len(self.members)), move)

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        if event.value != self.automatic:
            self.history.append((self.members, self.automatic))
            self.automatic = event.value
            self._sync_undo()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        action = event.button.id
        joined = self.query_one("#quota-group-members", SelectionList)
        others = self.query_one("#quota-group-unjoined", SelectionList)
        try:
            if action == "quota-sort-apply":
                mode = str(self.query_one("#quota-sort-mode", Select).value)
                ordered, missing = sort_members(self.state.path.parent, self.members, mode)
                current = self.members[joined.highlighted] if joined.highlighted is not None else None
                self._update(ordered, ordered.index(current) if current else None)
                en = self._lang() == "en"
                label = next(
                    (english if en else zh for key, zh, english in _SORT_LABELS if key == mode),
                    mode,
                )
                note = " · Save to apply" if en else " · 保存后生效"
                if missing:
                    note += f" · {missing} unknown last" if en else f" · {missing} 项未知置后"
                self.query_one("#quota-edit-status", Static).update(Text(label + note))
            elif action == "quota-add":
                selected = set(others.selected)
                if not selected and others.highlighted is not None:
                    available = [name for name in self.refs if name not in self.members]
                    if 0 <= others.highlighted < len(available):
                        selected = {available[others.highlighted]}
                self._update([*self.members, *(name for name in self.refs if name in selected)])
            elif action == "quota-remove":
                selected = set(joined.selected)
                if (
                    not selected
                    and joined.highlighted is not None
                    and 0 <= joined.highlighted < len(self.members)
                ):
                    selected = {self.members[joined.highlighted]}
                self._update(
                    [name for name in self.members if name not in selected],
                    joined.highlighted,
                )
            elif action == "quota-set-position":
                self._choose_position(joined)
            elif action == "quota-undo" and self.history:
                self.members, self.automatic = self.history.pop()
                checkbox = self.query_one(Checkbox)
                with checkbox.prevent(Checkbox.Changed):
                    checkbox.value = self.automatic
                self._display_members(joined.highlighted)
                self._sync_undo()
                self.query_one("#quota-edit-status", Static).update("")
            elif action == "quota-group-delete" and self.group_name:
                self.dismiss(GroupEdit(self.group_name, group_value(self.state, self.group_name), None))
            elif action == "quota-group-save":
                self._save()
            elif action == "quota-cancel":
                self.dismiss(None)
        except (OSError, ValueError) as error:
            self.query_one("#quota-edit-status", Static).update(Text(str(error)))

    def _save(self) -> None:
        en = self._lang() == "en"
        name = self.group_name or self.query_one("#quota-group-name", Input).value.strip()
        if not HOME_NAME.fullmatch(name):
            raise ValueError(
                "Group name must be 1-48 chars (letters, digits, _ or -)"
                if en
                else "输入 1–48 位英文字母、数字、下划线或短横线作为组名"
            )
        if self.group_name is None and name in self.state.groups:
            raise ValueError(
                "Group already exists; select it to edit"
                if en
                else "该组名已存在，请选择后编辑"
            )
        if not self.members or any(member not in self.refs for member in self.members):
            raise ValueError(
                "Add at least one Home and remove missing members"
                if en
                else "至少加入一个 Home，并移除目录已缺失的成员"
            )
        self.dismiss(GroupEdit(
            name,
            group_value(self.state, name),
            GroupValue(tuple(self.members), self.automatic),
            tuple(self.refs[member] for member in self.members),
        ))
