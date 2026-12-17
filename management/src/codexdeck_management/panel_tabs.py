"""Browse local rotation groups independently from Auto's saved selection."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from rich.text import Text
from textual.containers import HorizontalScroll
from textual.widgets import Button

from codex_auto.config_ui import fit
from codex_auto.quota_view import read_quota_views

from .panel_data import read_panel_config

if TYPE_CHECKING:
    from codex_auto.rotation import RotationState

    from .panel import QuotaPage


def load_views(page: QuotaPage, state: RotationState):
    active, views = read_quota_views(
        state, include_groups=True, confirmed=page._batch_confirmed, confirmed_scope=page._batch_scope,
    )
    page._active_group = active
    page._groups = {key: tuple(names) for key, names in state.groups.items()}
    page._group_views = views
    page._config = read_panel_config(page.directory, state, views[active])
    if page._following or page._browsing not in views:
        page._following = True
        page._browsing = active
    view = views[page._browsing]
    if page._batch_confirmed is not None:
        scope = view.group, frozenset(row.name for row in view.rows if row.in_scope)
        if scope != page._batch_scope and page._batch_scope and page._batch_scope[0] == view.group:
            page._batch_confirmed = None
    return view


class GroupTab(Button):
    def __init__(self, group: str | None):
        super().__init__(name=group, classes="quota-tab")
        self.group = group


def update_tabs(page: QuotaPage) -> None:
    view = page._view
    strip = page.query_one("#quota-tabs", HorizontalScroll)
    names = (None, *sorted(page._groups)) if view else ()
    buttons = list(strip.query(GroupTab))
    if tuple(b.group for b in buttons) != names:
        strip.remove_children()
        buttons = [GroupTab(name) for name in names]
        if buttons:
            strip.mount(*buttons)
    more = page.query_one("#quota-more-tabs", Button)
    more.display = sum(min(len(name or "全部"), 16) + 11 for name in names) > page._width() - 18
    if view is None:
        page._update_text("quota-batch-scope", "")
        return
    en = page._en()
    for button in buttons:
        group = button.group
        data = page._group_views[group]
        total = data.short.total
        current = group is not None and group == page._active_group
        selected = group == view.group
        title = group or ("All" if en else "全部")
        label = Text("● " if current else "")
        label.append(fit(title, 16), style="bold" if current else "")
        count = data.available_count
        token = "red" if count == 0 else "yellow" if count < total else "green"
        label.append(f" {count}/{total}", style=page._semantic_style(token))
        if str(button.label) != label.plain or getattr(button, "_badge_style", None) != label.spans:
            button.label = label
            button._badge_style = label.spans
        button.tooltip = title
        if selected and (not button.has_class("quota-tab-active") or getattr(button, "_shown_at", 0) != page._width()):
            button._shown_at = page._width()
            page.call_after_refresh(button.scroll_visible, animate=False)
        button.set_class(selected, "quota-tab-active")
    scope = view.group or ("All Homes" if en else "全部 Home")
    n = sum(row.in_scope and row.exists for row in view.rows)
    target = page._query_target
    info = (f"Batch · {scope} ({n})" if en else f"批量 · {scope}（{n}）")
    if target:
        info = ("Running · " if en else "查询中 · ") + target
    page._update_text("quota-batch-scope", info)


def config_line(page: QuotaPage) -> str:
    en = page._en()
    group = page._active_group
    config = page._config
    if group:
        active = ("Selected " if en else "已选组 ") + group
        if not page._group_views[group].available_count and not page._group_views[group].issue:
            active += " · No available Homes" if en else " · 组内暂无可用 Home"
    else:
        active = "Select or create a group (g)" if en else "未选组 · 按 g 创建或选择"
    if "CODEX_AUTO_HOME_GROUP" in os.environ:
        active += " (env)" if en else "（环境指定）"
    line = config.render(lang=page._lang())
    if not group:
        line = line.removesuffix(" · No group selected" if en else " · 未选择轮换组")
    return f"{active} · {line}"


def browse_menu(page: QuotaPage) -> None:
    """Offer full names even if a tab is clipped at the terminal edge."""
    from textual.containers import VerticalScroll
    from textual.widgets import OptionList, Static

    from .panel_common import QuotaDialog

    names = (None, *sorted(page._groups))
    en = page._en()

    class Browse(QuotaDialog):
        def compose(self):
            with VerticalScroll(classes="quota-dialog-body"):
                yield Static("Browse groups" if en else "浏览轮换组 · 不改变选组", classes="quota-dialog-title")
                yield OptionList(*(
                    ("● " if name and name == page._active_group else "") +
                    (name or ("All Homes" if en else "全部 Home")) for name in names
                ), id="quota-browse-list")
                yield Button("Back" if en else "返回", id="quota-cancel")

        def on_option_list_option_selected(self, event: OptionList.OptionSelected):
            self.dismiss(event.option_index)

        def on_button_pressed(self, event: Button.Pressed):
            self.dismiss(None)

    page.app.push_screen(
        Browse(autofocus="#quota-browse-list"),
        lambda index: page.browse_group(names[index]) if index is not None else None,
    )
