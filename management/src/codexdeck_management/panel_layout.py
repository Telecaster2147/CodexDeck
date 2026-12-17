"""Widget layout for the Home and quota page."""

from typing import Literal

from textual.app import ComposeResult
from textual.containers import Container, Horizontal, HorizontalScroll, Vertical, VerticalScroll
from textual.widgets import Button, DataTable, Static

from .panel_membership import Memberships


def _action(
    label: str, *, id: str, variant: Literal["default", "primary", "error"] = "default",
    disabled: bool = False,
) -> Button:
    button = Button(label, id=id, variant=variant, disabled=disabled)
    # Textual's stylesheet parser rejects an explicit zero for line-pad.
    button.styles.line_pad = 0
    return button


def compose_workspace() -> ComposeResult:
    yield Static("Home 切换与额度", id="quota-summary", markup=False)
    yield Static("", id="quota-config", markup=False)
    with Horizontal(id="quota-toolbar", classes="quota-actions"):
        yield HorizontalScroll(id="quota-tabs")
        yield _action("…", id="quota-more-tabs")
        yield _action("+", id="quota-create-group")
        yield _action("管理 g", id="quota-groups")
    with Container(id="quota-workspace"):
        with Vertical(id="quota-list-panel"):
            yield DataTable(
                id="quota-table",
                cursor_type="row",
                zebra_stripes=True,
                cursor_foreground_priority="renderable",
            )
            with Horizontal(classes="quota-actions"):
                yield _action("显示组外", id="quota-outsiders")
                yield Static("", id="quota-batch-scope", markup=False)
            with Horizontal(classes="quota-actions"):
                yield _action("只查额度 r", id="quota-refresh", variant="primary")
                yield _action("查询并唤醒 W", id="quota-wake")
                yield _action("停止 ^K", id="quota-stop", variant="error", disabled=True)
            with Horizontal(id="quota-group-actions", classes="quota-actions"):
                yield _action("启用本组", id="quota-activate")
                yield _action("编辑本组", id="quota-edit")
            with Horizontal(id="quota-management", classes="quota-actions"):
                yield _action("新建 n", id="quota-create")
                yield _action("自动轮换: 关 t", id="quota-toggle")
                yield _action("配置 i", id="quota-settings")
                yield _action("用法", id="quota-guide")
        with Vertical(id="quota-detail-panel"):
            yield Static("Home 详情", id="quota-detail-title", markup=False)
            with VerticalScroll(id="quota-detail-scroll"):
                yield Static("", id="quota-detail", markup=False)
            yield Memberships(id="quota-memberships")
            with Container(id="quota-card-actions", classes="quota-actions"):
                yield _action("刷新额度 R", id="quota-refresh-one", variant="primary")
                yield _action("单独唤醒 w", id="quota-wake-one")
                yield _action("设为默认 d", id="quota-default")
                yield _action("清除标记 c", id="quota-clear")
                yield _action("加入本组", id="quota-membership")
                yield _action("轮换记录 h", id="quota-history")
                yield _action("复制路径", id="quota-copy")
                yield _action("删除 x", id="quota-delete", variant="error")
    yield Static("", id="quota-receipt", markup=False)
