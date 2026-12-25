"""Home management against Auto's shared state and locks."""

from __future__ import annotations

import os
import shlex
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Button, Checkbox, Input, Static

from codex_auto import cli
from codex_auto.cli import edit_settings
from codex_auto.home_delete import HomeInventory
from codex_auto.homes import (
    DEFAULT_HOME,
    HOME_NAME,
    HOME_SETTING,
    create_home,
    delete_home,
    describe_home_inventory,
    home_path,
)
from codex_auto.rotation import RotationState

from .panel_common import MarkedCheckbox, QuotaDialog


@dataclass(frozen=True)
class HomeRef:
    name: str
    path: Path
    device: int
    inode: int


def home_ref(name: str) -> HomeRef:
    path = home_path(name).resolve(strict=True)
    if not path.is_dir():
        raise ValueError(f"Home 目录缺失 · {name}")
    stat = path.stat()
    return HomeRef(name, path, stat.st_dev, stat.st_ino)


def verify_home(expected: HomeRef) -> None:
    if home_ref(expected.name) != expected:
        raise ValueError(f"Home 目录已变化 · {expected.name}，请重新选择")


def saved_default(values: dict[str, str]) -> str:
    return values.get(HOME_SETTING, DEFAULT_HOME)


@dataclass(frozen=True)
class DefaultConflict:
    name: str


def effective_group(state: RotationState) -> str | None:
    return os.environ.get("CODEX_AUTO_HOME_GROUP", state.selected) or None


@dataclass(frozen=True)
class DefaultPlan:
    home: HomeRef
    expected: str
    group: str | None = None
    members: tuple[str, ...] = ()


def set_default(directory: Path, plan: DefaultPlan, *, en: bool = False) -> str | DefaultConflict:
    reselected = plan.home.name if plan.expected == plan.home.name else None
    with edit_settings(directory, reselect_default=reselected) as settings:
        if (current := saved_default(settings)) != plan.expected:
            return DefaultConflict(current)
        state = RotationState(directory)
        if plan.group is None:
            verify_home(plan.home)
        else:
            with state.edit():
                verify_home(plan.home)
                if (
                    effective_group(state) != plan.group
                    or tuple(state.groups.get(plan.group, ())) != plan.members
                ):
                    raise ValueError(
                        "Current rotation group changed. Review and try again."
                        if en else "当前轮换组已变更，请重新查看后再设置"
                    )
                if plan.home.name not in state.groups[plan.group]:
                    state.groups[plan.group].append(plan.home.name)
        settings[HOME_SETTING] = plan.home.name
    from codex_auto.config_sync import automatic
    from codex_auto.session_sync import request

    request(plan.home.path)
    automatic(directory)
    if en:
        suffix = f" · joined {plan.group}" if plan.group else ""
        return f"Default set · {plan.home.name}{suffix}"
    suffix = f"并已加入轮换组 {plan.group}" if plan.group else ""
    return f"已设为默认 · {plan.home.name}{suffix}"


@dataclass(frozen=True)
class CreatedHome:
    name: str
    path: Path
    joined: tuple[str, ...]
    made_default: bool
    aligned: bool = False

    @property
    def login_command(self) -> str:
        return f"CODEX_HOME={shlex.quote(str(self.path))} codex login"


def create_managed_home(
    directory: Path,
    name: str,
    expected_default: str | None,
    *,
    expected_groups: tuple[str, ...],
) -> CreatedHome | DefaultConflict:
    context = edit_settings(directory) if expected_default is not None else nullcontext({})
    with context as settings:
        if expected_default is not None and (current := saved_default(settings)) != expected_default:
            return DefaultConflict(current)
        state = RotationState(directory)

        align = cli.align_new_home(directory)

        def create() -> Path:
            if tuple(sorted(state.auto_join)) != expected_groups:
                raise ValueError("自动加入的组已变更，请重新打开创建表单")
            return create_home(name, align=align, directory=directory)

        joined = state.register_home(name, create=create)
        if expected_default is not None:
            settings[HOME_SETTING] = name
    target = home_ref(name).path
    if expected_default is not None:
        from codex_auto.session_sync import request

        request(target)
    return CreatedHome(name, target, tuple(joined), expected_default is not None, align)


@dataclass(frozen=True)
class DeletePlan:
    home: HomeRef
    groups: tuple[str, ...]
    default: bool
    shared: tuple[str, ...]
    empty_groups: tuple[str, ...]
    inventory: HomeInventory


def describe_deletion(directory: Path, home: HomeRef) -> DeletePlan:
    if home.name == DEFAULT_HOME:
        raise ValueError("主 Home 不能删除")
    verify_home(home)
    state = RotationState(directory)
    groups, empty_groups = state.deletion_groups(home.name)
    inventory = describe_home_inventory(home.name)
    return DeletePlan(
        home, groups, saved_default(cli.load_settings(directory)) == home.name,
        tuple(item.name for item in inventory.items if item.action == "shared"),
        empty_groups, inventory,
    )


def remove_managed_home(directory: Path, plan: DeletePlan, *, retire: bool, en: bool = False) -> str:
    name = plan.home.name
    if name == DEFAULT_HOME:
        raise ValueError("Primary Home cannot be deleted" if en else "主 Home 不能删除")
    state = RotationState(directory)

    archived = None

    def remove() -> None:
        nonlocal archived
        if describe_deletion(directory, plan.home) != plan:
            raise ValueError(
                "Home files or settings changed. Review again before deleting."
                if en else "Home 文件或设置已变化，请重新查看后再删除"
            )
        archived = delete_home(name, expected=plan.inventory, retire=retire, purge=not retire)

    with edit_settings(directory) as settings:
        state.forget_home(name, remove=remove)
        reset_default = saved_default(settings) == name
        if reset_default:
            settings[HOME_SETTING] = DEFAULT_HOME
    if reset_default:
        from codex_auto.session_sync import request

        request(home_path(DEFAULT_HOME))
    if en:
        return f"Archived Home · {name} · {archived}" if archived else f"Deleted Home · {name}"
    return f"已归档 Home · {name} · {archived}" if archived else f"已删除 Home · {name}"


def clear_marker(
    directory: Path, target: HomeRef, expected: tuple[int, bool, int | None], *, en: bool = False,
) -> str:
    state = RotationState(directory)
    with state.edit():
        verify_home(target)
        if not expected[1] or state.quota_version(target.name) != expected:
            raise ValueError(
                "Quota marker changed. Review again before clearing."
                if en else "额度标记已变化，请重新查看后再清除"
            )
        state.set_quota_marker(target.name, blocked=False, until=None)
    return f"Cleared quota marker · {target.name}" if en else f"已清除额度标记 · {target.name}"


class CreateHomeDialog(QuotaDialog):
    def __init__(self, automatic: tuple[str, ...]) -> None:
        super().__init__(autofocus="#quota-home-name")
        self.automatic = automatic

    def compose(self) -> ComposeResult:
        en = self._lang() == "en"
        auto_label = "Auto-join · " if en else "自动加入 · "
        none_label = "None" if en else "无"
        with Vertical(classes="quota-dialog-card"):
            yield Static("Create Home" if en else "创建 Home", classes="quota-dialog-title")
            with VerticalScroll(classes="quota-dialog-body"):
                yield Input(
                    placeholder="Home name" if en else "Home 名称",
                    max_length=48,
                    compact=True,
                    id="quota-home-name",
                )
                yield MarkedCheckbox(
                    "Set as default" if en else "设为默认",
                    value=False,
                    id="quota-create-default",
                )
                yield Static(
                    Text(auto_label + (", ".join(self.automatic) if en else "、".join(self.automatic) if self.automatic else none_label))
                    if self.automatic
                    else Text(auto_label + none_label),
                    classes="quota-dialog-detail",
                )
                yield Static("", id="quota-create-error")
            with Vertical(classes="quota-dialog-footer"):
                with Horizontal(classes="quota-dialog-actions"):
                    yield Button("Create" if en else "创建", id="quota-create-save", variant="primary")
                    yield Button("Back Esc" if en else "返回 Esc", id="quota-cancel")

    def _save(self) -> None:
        en = self._lang() == "en"
        name = self.query_one(Input).value.strip()
        if not HOME_NAME.fullmatch(name):
            self.query_one("#quota-create-error", Static).update(
                "Name must be 1-48 chars (letters, digits, _ or -)"
                if en
                else "输入 1–48 位英文字母、数字、下划线或短横线作为 Home 名称",
            )
            return
        self.dismiss((name, self.query_one(Checkbox).value))

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self._save()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "quota-create-save":
            self._save()
        elif event.button.id == "quota-cancel":
            self.dismiss(None)
