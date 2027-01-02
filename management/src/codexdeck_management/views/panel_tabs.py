"""Browse local rotation groups independently from Auto's saved selection."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from rich.text import Text
from textual.containers import HorizontalScroll
from textual.widgets import Button

from codex_auto.config_ui import cell_width, fit
from codex_auto.quota_view import read_quota_views

from ..panel_data import read_panel_config

if TYPE_CHECKING:
    from codex_auto.rotation import RotationState

    from ..panel import QuotaPage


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

    def on_mount(self) -> None:
        if self.has_class("quota-tab-active"):
            self.call_after_refresh(self.scroll_visible, animate=False, top=False)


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
    en = page._en()
    more = page.query_one("#quota-more-tabs", Button)
    if view is None:
        more.display = False
        page._update_text("quota-batch-scope", "")
        return
    tabs_cells = sum(
        (2 if name is not None and name == page._active_group else 0)
        + min(cell_width(name or ("All" if en else "全部")), 16)
        + len(f" {page._group_views[name].available_count}/{page._group_views[name].short.total}")
        + 3
        for name in names
    )
    more.display = tabs_cells > max(1, page._width() - 6)
    active_button: GroupTab | None = None
    for button in buttons:
        group = button.group
        data = page._group_views[group]
        total = data.short.total
        current = group is not None and group == page._active_group
        selected = group == view.group
        title = group or ("All" if en else "全部")
        label = Text("★ " if current else "")
        label.append(fit(title, 16), style="bold" if current else "")
        count = data.available_count
        token = "red" if count == 0 else "yellow" if count < total else "green"
        label.append(f" {count}/{total}", style=page._semantic_style(token))
        if str(button.label) != label.plain or getattr(button, "_badge_style", None) != label.spans:
            button.label = label
            button._badge_style = label.spans
        button.tooltip = title
        if selected:
            active_button = button
        button.set_class(selected, "quota-tab-active")
    if active_button is not None and (
        getattr(active_button, "_shown_at", 0) != page._width()
        or getattr(strip, "_scrolled_group", "__unset__") != view.group
    ):
        active_button._shown_at = page._width()
        strip._scrolled_group = view.group
        page.call_after_refresh(active_button.scroll_visible, animate=False, top=False)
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


def config_line_text(page: QuotaPage) -> Text:
    en = page._en()
    lang = page._lang()
    group = page._active_group
    config = page._config
    primary = page._semantic_style("cyan")
    success = page._semantic_style("green")
    warning = page._semantic_style("yellow")
    group_style = f"bold {primary}" if primary and primary != "dim" else "bold"
    out = Text()
    if group:
        out.append("Selected " if en else "已选组 ", style="dim")
        out.append(group, style=group_style)
        if not page._group_views[group].available_count and not page._group_views[group].issue:
            out.append(" · ", style="dim")
            out.append("No available Homes" if en else "组内暂无可用 Home", style=warning)
    else:
        out.append("Select or create a group (g)" if en else "未选组 · 按 g 创建或选择", style="dim")
    if "CODEX_AUTO_HOME_GROUP" in os.environ:
        out.append(" (env)" if en else "（环境指定）", style=warning)

    from ..panel_data import translate_blocker

    out.append(" · ", style="dim")
    out.append("Next default " if en else "下次默认 ", style="dim")
    out.append(config.default)
    paused_by_codex_home = config.switch_enabled and config.blocker == "显式指定 Home"
    if paused_by_codex_home:
        out.append(" · ", style="dim")
        out.append(
            "Rotation paused (CODEX_HOME set)" if en else "自动轮换 暂停（终端设了 CODEX_HOME）",
            style=warning,
        )
        return out
    out.append(" · ", style="dim")
    if config.blocker and config.switch_enabled:
        sw_label = "Auto-rotate Inactive" if en else "自动轮换 未生效"
        sw_style = warning
    elif config.switch_enabled:
        sw_label = "Auto-rotate On" if en else "自动轮换 开"
        sw_style = success
    else:
        sw_label = "Auto-rotate Off" if en else "自动轮换 关"
        sw_style = "dim"
    out.append(sw_label, style=sw_style)
    if "CODEX_HOME" in config.overrides:
        out.append(" · ", style="dim")
        env_home = config.launch_home or ("external" if en else "外部目录")
        out.append(f"Env Home {env_home}" if en else f"环境 Home {env_home}", style=warning)
    if config.blocker and (group or config.blocker != "未选择轮换组"):
        out.append(" · ", style="dim")
        blocker = translate_blocker(config.blocker, lang) if en else config.blocker
        out.append(blocker, style=warning)
    return out


def browse_menu(page: QuotaPage, *, member: str | None = None) -> None:
    """Offer full names even if a tab is clipped at the terminal edge."""
    from textual.containers import Horizontal, Vertical, VerticalScroll
    from textual.widgets import OptionList, Static

    from ..panel_common import QuotaDialog

    names: tuple[str | None, ...] = (None, *sorted(page._groups))
    en = page._en()
    title = "Browse groups" if en else "浏览轮换组 · 不改变选组"
    if member is not None:
        names = tuple(name for name in sorted(page._groups) if member in page._groups[name])
        title = f"Groups · {member}" if en else f"所属轮换组 · {member}"

    def _entry(name: str | None) -> str:
        prefix = "★ " if name and name == page._active_group else ""
        label = name or ("All Homes" if en else "全部 Home")
        data = page._group_views.get(name)
        if data is not None:
            return f"{prefix}{label} · {data.available_count}/{data.short.total}"
        return f"{prefix}{label}"

    class Browse(QuotaDialog):
        def compose(self):
            with Vertical(classes="quota-dialog-card"):
                yield Static(
                    title,
                    classes="quota-dialog-title",
                )
                with VerticalScroll(classes="quota-dialog-body"):
                    yield OptionList(*(_entry(name) for name in names), id="quota-browse-list")
                with Vertical(classes="quota-dialog-footer"):
                    with Horizontal(classes="quota-dialog-actions"):
                        yield Button("Back Esc" if en else "返回 Esc", id="quota-cancel")

        def on_option_list_option_selected(self, event: OptionList.OptionSelected):
            self.dismiss(event.option_index)

        def on_button_pressed(self, event: Button.Pressed):
            self.dismiss(None)

    page.app.push_screen(
        Browse(autofocus="#quota-browse-list"),
        lambda index: page.browse_group(names[index]) if index is not None else None,
    )
