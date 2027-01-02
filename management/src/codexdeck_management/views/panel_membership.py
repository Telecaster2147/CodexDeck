"""Browse a Home's memberships and edit one membership at a time."""

from __future__ import annotations

from typing import TYPE_CHECKING

from textual.app import ComposeResult
from textual.containers import Horizontal, HorizontalScroll, Vertical, VerticalScroll
from textual.reactive import reactive
from textual.widgets import Button, OptionList, Static
from textual.widgets.option_list import Option

from codex_auto.cli import load_settings
from codex_auto.config_ui import cell_width, fit
from codex_auto.quota_view import QuotaRow
from codex_auto.rotation import RotationState

from ..groups import GroupValue, group_value
from ..homes import home_ref, saved_default
from ..membership import RemovalImpact, edit_membership, removal_impact
from ..panel_common import Choice, ChoiceDialog, QuotaDialog

if TYPE_CHECKING:
    from ..panel import QuotaPage


class _JoinPicker(QuotaDialog):
    def __init__(self, home: str, groups: dict[str, GroupValue]) -> None:
        super().__init__(autofocus="#quota-join-options")
        self.home = home
        self.groups = groups

    def compose(self) -> ComposeResult:
        en = self._lang() == "en"
        with Vertical(classes="quota-dialog-card"):
            title = f"Join group · {self.home}" if en else f"加入轮换组 · {self.home}"
            yield Static(title, classes="quota-dialog-title")
            with VerticalScroll(classes="quota-dialog-body"):
                yield OptionList(*(
                    Option(f"{group} · {len(value.members)}", id=group)
                    for group, value in self.groups.items()
                ), id="quota-join-options")
            with Vertical(classes="quota-dialog-footer"):
                with Horizontal(classes="quota-dialog-actions"):
                    yield Button("Back Esc" if en else "返回 Esc", id="quota-cancel")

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
    tags = reactive[tuple[tuple[str | None, str, bool, bool, str], ...]]((), recompose=True)
    page: QuotaPage

    def compose(self) -> ComposeResult:
        for name, label, active, joining, tooltip in self.tags:
            button_id = "quota-join-other" if joining else None
            if name is None:
                button_id = "quota-more-memberships"
            button = Button(
                label, name=name, id=button_id,
                classes="quota-membership-tag membership-active" if active else "quota-membership-tag",
                tooltip=tooltip,
            )
            button.styles.line_pad = 0
            yield button

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        name = event.button.name
        if event.button.id == "quota-join-other":
            if name == self.page._selected_name():
                self.page._safe_invoke(lambda: change_membership(self.page, choose=True))
        elif event.button.id == "quota-more-memberships":
            from .panel_tabs import browse_menu

            if member := self.page._selected_name():
                browse_menu(self.page, member=member)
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
        button.label = "Join Group" if en else "选择加组"
    elif row and row.name in groups[current]:
        button.label = "Leave Group" if en else "移出本组"
    else:
        button.label = "Join Group" if en else "加入本组"
    button.tooltip = f"{button.label} m" + (" · Join another M" if en else " · 加入其他组 M")
    tags: list[tuple[str | None, str, bool, bool, str]] = []
    if row is not None:
        member_groups = [
            (group, members) for group, members in sorted(groups.items()) if row.name in members
        ]
        can_join = row.exists and any(row.name not in members for members in groups.values())
        avail = strip.content_size.width
        if avail <= 0:
            width = page._width()
            if width >= 100:
                usable = max(96, width - 2) - 1
                avail = min(48, max(34, (usable * 3) // 8)) - 4
            else:
                avail = max(24, width - 4)
        # Each Textual Button adds 2 cols internal label padding even with CSS padding: 0, plus 1 col margin-right.
        # Put active group first when truncating so it stays visible even with many groups.
        raw_items = [
            (group, members, group == page._active_group, f"{members.index(row.name) + 1}/{len(members)}")
            for group, members in member_groups
        ]
        join_label = "+ Join" if en else "+ 加组"
        join_w = (cell_width(join_label) + 2 + (1 if raw_items else 0)) if can_join else 0

        def _chip_width(label_text: str, *, last: bool) -> int:
            return cell_width(label_text) + 2 + (0 if last else 1)

        total_w = sum(
            _chip_width(f"{'★ ' if active else ''}{group} {pos}", last=(i == len(raw_items) - 1 and not can_join))
            for i, (group, _, active, pos) in enumerate(raw_items)
        ) + join_w
        if total_w <= avail:
            for group, _, active, pos in raw_items:
                marker = "★ " if active else ""
                tooltip = ("Active rotation group" if en else "生效轮换组") if active else group
                tags.append((group, f"{marker}{group} {pos}", active, False, tooltip))
        else:
            # First try shrinking group names while keeping all chips + '+ Join'.
            overhead = sum(
                (2 if active else 0) + 1 + len(pos) + 3 for _, _, active, pos in raw_items
            ) - (1 if raw_items and not can_join else 0) + join_w
            per_name = (avail - overhead) // len(raw_items) if raw_items else 0
            if per_name >= 4:
                for group, _, active, pos in raw_items:
                    marker = "★ " if active else ""
                    tooltip = ("Active rotation group" if en else "生效轮换组") if active else group
                    tags.append((group, f"{marker}{fit(group, per_name)} {pos}", active, False, tooltip))
            else:
                # Too many groups to fit every chip in one row: fit active first, then others, keeping '+ Join'.
                prioritized = sorted(raw_items, key=lambda item: (not item[2], item[0]))
                used = join_w
                shown_items = []
                for idx, item in enumerate(prioritized):
                    group, _, active, pos = item
                    remaining_more = len(prioritized) - (idx + 1)
                    reserve_more = (cell_width(f"+{remaining_more}") + 3) if remaining_more > 0 else 0
                    label_full = f"{'★ ' if active else ''}{fit(group, 10)} {pos}"
                    w = cell_width(label_full) + 3
                    if used + w + reserve_more <= avail or not shown_items:
                        shown_items.append((group, label_full, active))
                        used += w
                    else:
                        break
                for group, label_text, active in shown_items:
                    tooltip = ("Active rotation group" if en else "生效轮换组") if active else group
                    tags.append((group, label_text, active, False, tooltip))
                omitted = len(prioritized) - len(shown_items)
                if omitted > 0:
                    extra_names = ", ".join(item[0] for item in prioritized[len(shown_items):])
                    tags.append((None, f"+{omitted}", False, False, extra_names))
        if can_join:
            tags.append((row.name, join_label, False, True, "Join another group" if en else "加入其他轮换组"))
    strip.tags = tuple(tags)
    strip.display = bool(tags)
