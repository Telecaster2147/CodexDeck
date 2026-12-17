"""Browse a Home's memberships and edit one membership at a time."""

from __future__ import annotations

from typing import TYPE_CHECKING

from textual.app import ComposeResult
from textual.containers import HorizontalScroll, VerticalScroll
from textual.reactive import reactive
from textual.widgets import Button, OptionList, Static
from textual.widgets.option_list import Option

from codex_auto.cli import load_settings
from codex_auto.quota_view import QuotaRow
from codex_auto.rotation import RotationState

from .groups import GroupValue, group_value
from .homes import home_ref, saved_default
from .membership import RemovalImpact, edit_membership, removal_impact
from .panel_common import Choice, ChoiceDialog, QuotaDialog

if TYPE_CHECKING:
    from .panel import QuotaPage


class _JoinPicker(QuotaDialog):
    def __init__(self, home: str, groups: dict[str, GroupValue]) -> None:
        super().__init__(autofocus="#quota-join-options")
        self.home = home
        self.groups = groups

    def compose(self) -> ComposeResult:
        en = self._lang() == "en"
        with VerticalScroll(classes="quota-dialog-body"):
            title = f"Join group · {self.home}" if en else f"加入轮换组 · {self.home}"
            yield Static(title, classes="quota-dialog-title")
            yield OptionList(*(
                Option(f"{group} · {len(value.members)}", id=group)
                for group, value in self.groups.items()
            ), id="quota-join-options")
            yield Button("Back" if en else "返回", id="quota-cancel")

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option_id)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(None)


def change_membership(page: QuotaPage, *, choose: bool = False) -> None:
    name = page._selected_name()
    row = page._rows.get(name or "")
    if row is None or not row.exists or page._view is None:
        return
    home = home_ref(row.name)
    state = RotationState(page.directory)
    en = page._en()

    def save(group: str, expected: GroupValue, removal: RemovalImpact | None = None) -> None:
        title = "Update group membership" if en else "更新组归属"
        page._run(
            title,
            lambda _: edit_membership(page.directory, home, group, expected, removal=removal, en=en),
            lane="config",
        )

    group = page._view.group
    if choose or group is None or group not in page._groups:
        options = {
            candidate: value for candidate, members in sorted(page._groups.items())
            if home.name not in members and (value := group_value(state, candidate)) is not None
            and value.members == members
        }
        if options:
            page.app.push_screen(
                _JoinPicker(home.name, options),
                lambda choice: save(choice, options[choice]) if choice is not None and choice in options else None,
            )
        else:
            if page._groups:
                message = "No other groups to join" if en else "没有其他可加入的轮换组"
                if any(home.name not in members for members in page._groups.values()):
                    message = "Groups changed. Review them and try again." if en else "轮换组已变更，请重新查看后再试"
            else:
                message = "Create a group in Rotation Groups (g)" if en else "请先打开轮换组（g）创建一组"
            page._notice(message, severity="warn")
        return

    expected = group_value(state, group)
    if expected is None or expected.members != page._groups[group]:
        page._notice(
            "Group changed. Review it and try again." if en else "轮换组已变更，请重新查看后再试",
            severity="warn",
        )
    elif home.name not in expected.members:
        save(group, expected)
    else:
        impact = removal_impact(state, group, saved_default(load_settings(page.directory)), home.name)
        details = [(
            "Home data and running sessions are retained."
            if en else "保留 Home 数据，已运行的会话继续运行。"
        )]
        if impact.default:
            details.append(
                ("This Home remains the default. It will be outside the active rotation group."
                 if en else "此 Home 继续作为默认 Home，移出后将不在生效轮换组内。")
                if impact.active and len(expected.members) > 1
                else ("This Home remains the default." if en else "此 Home 继续作为默认 Home。")
            )
        if len(expected.members) == 1:
            details.append("The group will be deleted." if en else "此组将被删除。")
            if impact.selected:
                details.append("The saved group selection will be cleared." if en else "保存的选组将被清除。")
            if impact.override:
                details.append(
                    "The environment override will point to a missing group."
                    if en else "环境覆盖仍会指向此组，轮换组将不可用。"
                )
        page.app.push_screen(
            ChoiceDialog(
                f"Remove · {home.name} · {group}" if en else f"移出 · {home.name} · {group}",
                "\n".join(details),
                (Choice("quota-remove-membership", "Remove" if en else "移出", "warning"),),
                tone="warning",
            ),
            lambda choice: save(group, expected, impact) if choice else None,
        )


class Memberships(HorizontalScroll):
    tags = reactive[tuple[tuple[str, str, bool, bool, str], ...]]((), recompose=True)
    page: QuotaPage

    def compose(self) -> ComposeResult:
        for name, label, active, joining, tooltip in self.tags:
            yield Button(
                label, name=name, id="quota-join-other" if joining else None,
                classes="quota-membership-tag membership-active" if active else "quota-membership-tag",
                tooltip=tooltip,
            )

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        name = event.button.name
        if event.button.id == "quota-join-other":
            if name == self.page._selected_name():
                self.page._safe_invoke(lambda: change_membership(self.page, choose=True))
        elif name is not None and name in self.page._groups:
            self.page.browse_group(name)


def update_memberships(page: QuotaPage, row: QuotaRow | None) -> None:
    strip = page.query_one("#quota-memberships", Memberships)
    strip.page = page
    groups = page._groups
    current = page._view.group if page._view else None
    en = page._en()
    button = page.query_one("#quota-membership", Button)
    button.disabled = row is None or not row.exists
    if current is None or current not in groups:
        button.label = "Join group" if en else "选择加组"
    elif row and row.name in groups[current]:
        button.label = "Remove" if en else "移出本组"
    else:
        button.label = "Join" if en else "加入本组"
    tags = []
    if row is not None:
        for group, members in sorted(groups.items()):
            if row.name in members:
                active = group == page._active_group
                marker = "*" if active else ""
                tooltip = ("Active rotation group" if en else "生效轮换组") if active else group
                tags.append((group, f"{marker}{group} {members.index(row.name) + 1}/{len(members)}", active, False, tooltip))
        if row.exists and any(row.name not in members for members in groups.values()):
            tags.append((row.name, "+", False, True, "Join another group" if en else "加入其他轮换组"))
    strip.tags = tuple(tags)
