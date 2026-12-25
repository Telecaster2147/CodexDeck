"""Compact inline terminal settings, with immediate persistent saves."""

from __future__ import annotations

import os
import re
import shutil
import sys
import time
import unicodedata
from pathlib import Path

from . import recovery_policy, sync_settings
from .cli import (
    align_new_home,
    edit_settings,
    load_settings,
    parse_wrapper_args,
    set_new_home_alignment,
)
from .constants import AUTO_DIR, VERSION
from .group_sort import SORT_MODES, sort_members
from .home_archive import archive_path
from .homes import (
    DEFAULT_HOME,
    HOME_SETTING,
    create_home,
    delete_home,
    describe_home_inventory,
    home_label,
    home_path,
    list_homes,
)
from .rotation import RotationState
from .show import home_indicator, home_order, quota_query_status, show_config, terminal_style

BACK = {"", "q", "b", "\x1b"}


def save_settings(changes: dict[str, str]) -> None:
    with edit_settings(AUTO_DIR, reselect_default=changes.get(HOME_SETTING)) as values:
        values.update(changes)


def fit(text: str, width: int) -> str:
    """Measure terminal cells, including Chinese names and combining characters."""
    text = "".join(c for c in str(text) if not unicodedata.category(c).startswith("C"))
    if width <= 0:
        return ""
    if cell_width(text) <= width:
        return text
    if width == 1:
        return "…"
    result, cells = "", 0
    for char in text:
        size = cell_width(char)
        if cells + size > width - 1:
            return result + "…"
        result += char
        cells += size
    return result


def cell_width(text: str) -> int:
    return sum(
        0
        if unicodedata.combining(char)
        else 2
        if unicodedata.east_asian_width(char) in {"W", "F"}
        else 1
        for char in text
    )


class Panel:
    """Line-oriented UI keeps native editing, suspend, and scrollback available."""

    def width(self) -> int:
        return max(12, min(80, shutil.get_terminal_size((80, 24)).columns - 1))

    def styled(self, text: str, style: str) -> str:
        return terminal_style(text, style)

    def line(self, text: str = "", style: str = "") -> None:
        print(self.styled(fit(text, self.width()), style))

    def heading(self, title: str) -> None:
        self.line()
        self.line(f"  CODEX AUTO  /  {title}   v{VERSION}", "1;36")
        char = "-" if os.environ.get("TERM") == "dumb" else "─"
        self.line(char * min(76, self.width()), "2")

    def row(self, key: str, label: str, value: str) -> None:
        pad = max(1, 24 - cell_width(label))
        self.line(f"  {key}  {label}{' ' * pad}{value}")

    def home(self, label: str, state: RotationState, name: str | None, now: float) -> None:
        status = home_indicator(state, name, now, color=False)
        label_width = self.width() - cell_width(status) - 1
        indicator = home_indicator(state, name, now)
        if label_width < max(12, cell_width(label)):
            self.line(label)
            indent = "     " if label.startswith("  ") else "  "
            if cell_width(indent) + cell_width(status) <= self.width():
                print(f"{indent}{indicator}")
            else:
                print(indicator)
        else:
            print(f"{fit(label, label_width)} {indicator}")

    def read(self, prompt: str = "选择 > ") -> str:
        return input(prompt).strip()

    def pause(self) -> None:
        self.read("Enter 返回 > ")


def _delete_sub_home(panel: Panel, current: Path, state: RotationState, name: str) -> tuple[Path, str]:
    plan = describe_home_inventory(name)
    panel.line(f"移除子 Home · {name}")
    panel.line("1 归档保留（推荐，可手动恢复） · 2 彻底删除（不可撤销）")
    choice = panel.read("选择方式，Enter 取消 > ")
    if choice not in {"1", "2"}:
        return current, "已取消删除"
    retire = choice == "1"
    if retire:
        panel.line(f"移除子 Home 并归档完整目录 · {name}", "33")
        panel.line(f"归档位置 · {archive_path(plan.path)}")
        panel.line("登录文件保存在私有归档中。依赖原路径的引用需要复核。")
    else:
        panel.line(f"将永久删除子 Home · {name}", "31")
        panel.line("包括登录态、图片、技能和缓存。保留共享正文，先保护历史和 Goal。")
    for line in plan.describe(retire=retire, purge=not retire).splitlines():
        panel.line(line)
    affected, empty = state.deletion_groups(name)
    if affected:
        panel.line("受影响的轮换组 · " + "、".join(affected))
    if empty:
        panel.line("删除空组 · " + "、".join(empty))
    is_default = load_settings(state.path.parent).get(HOME_SETTING) == name
    if is_default:
        panel.line(f"默认 Home 将恢复为 {DEFAULT_HOME}。")
    action = "归档" if retire else "彻底删除"
    if panel.read(f"再次输入 {name} 确认{action} > ") != name:
        return current, "已取消删除"

    archived = None
    with edit_settings(state.path.parent) as settings:
        def remove() -> None:
            nonlocal archived
            if state.deletion_groups(name) != (affected, empty) or (settings.get(HOME_SETTING) == name) != is_default:
                raise ValueError("Home 的轮换组或默认设置已变化，请重新预览")
            archived = delete_home(name, expected=plan, retire=retire, purge=not retire)

        state.forget_home(name, remove=remove)
        if is_default:
            settings[HOME_SETTING] = DEFAULT_HOME
    if is_default:
        from .session_sync import request

        request(home_path(DEFAULT_HOME))
    receipt = f"已归档子 Home · {name} · {archived}" if archived else f"已删除子 Home · {name}"
    return home_path(DEFAULT_HOME) if current == plan.path else current, receipt


def select_home(panel: Panel, current: Path, state: RotationState) -> tuple[Path, str]:
    panel.heading("Codex Home")
    panel.line(quota_query_status(state.path.parent), "2")
    names = list_homes()
    now = time.time()
    current_name = next((name for name in names if home_path(name) == current), None)
    panel.home(f"当前 · {home_label(current)}", state, current_name, now)
    for index, name in enumerate(names, 1):
        current_label = "（当前）" if name == current_name else ""
        panel.home(f"  {index}  {name}{current_label}", state, name, now)
    panel.line("n 新建并切换 · d 删除子 Home · Enter 返回", "2")
    joined = []
    choice = panel.read("选择 Home > ")
    if choice in BACK:
        return current, "已返回配置"
    if choice.lower() == "d":
        name = panel.read("输入要删除的子 Home 名称（空行返回） > ")
        if not name:
            return current, "已取消删除"
        if name not in names or name == DEFAULT_HOME:
            raise ValueError("请选择列表中已有的子 Home")
        return _delete_sub_home(panel, current, state, name)
    if choice.lower() == "n":
        name = panel.read("新 Home 名称（空行返回） > ")
        if not name:
            return current, "已取消新建"
        config, _, _ = parse_wrapper_args([])
        group = config["home_group"] if config["home_group"] is not None else state.selected
        extra_group = None
        if group in state.groups and group not in state.auto_join:
            while True:
                answer = panel.read(f"将 {name} 加入当前轮换组 {group}？[Y/n] ").lower()
                if answer in ("", "y", "yes", "n", "no"):
                    extra_group = group if answer in ("", "y", "yes") else None
                    break
                if answer in BACK:
                    return current, "已取消新建"
                panel.line("请输入 y 或 n，回车默认加入。")
        align = align_new_home(state.path.parent)
        if align:
            panel.line("正在为新 Home 建立本地会话索引…")
        joined = state.register_home(
            name, extra_group, create=lambda: create_home(name, align=align, directory=state.path.parent),
        )
        if align:
            panel.line("新 Home 会话索引已对齐", "32")
        target = home_path(name)
    else:
        if not choice.isascii() or not choice.isdigit() or not 1 <= int(choice) <= len(names):
            raise ValueError("请输入 Home 编号、n 或 d")
        name = names[int(choice) - 1]
        target = home_path(name)
    save_settings({HOME_SETTING: name})
    from .session_sync import request

    request(target)
    if choice.lower() != "n":
        from .config_sync import automatic

        automatic(state.path.parent)
    if joined:
        panel.line("已加入轮换组 · " + "、".join(joined), "32")
    notice = f"已切换 Home · {name}"
    if os.environ.get("CODEX_HOME"):
        notice += "（下次启动仍优先使用显式 CODEX_HOME）"
    return target, notice


def _group_numbers(raw: str, count: int) -> list[int]:
    parts = [part.strip() for part in raw.replace("，", ",").split(",")]
    if any(not part.isascii() or not part.isdecimal() for part in parts):
        raise ValueError("请输入逗号分隔的编号")
    numbers = [int(part) - 1 for part in parts]
    if any(index < 0 or index >= count for index in numbers):
        raise ValueError("编号超出列表范围")
    if len(set(numbers)) != len(numbers):
        raise ValueError("编号不能重复")
    return numbers


def _edit_members(raw: str, members: list[str], available: list[str]) -> list[str]:
    if raw == "a":
        return members + available
    if raw.startswith(("+", "-")):
        names = members + available
        indices = _group_numbers(raw[1:], len(names))
        if raw.startswith("+"):
            if any(i < len(members) for i in indices):
                raise ValueError("只能添加未加入的 Home")
            return members + [names[i] for i in indices]
        if any(i >= len(members) for i in indices):
            raise ValueError("只能移除组内成员")
        return [name for i, name in enumerate(members) if i not in indices]
    move = re.fullmatch(r"([ms])\s*([0-9]+)[,，\s]+([0-9]+)", raw)
    if move:
        first, second = _group_numbers(f"{move[2]},{move[3]}", len(members))
        result = members.copy()
        if move[1] == "m":
            result.insert(second, result.pop(first))
        else:
            result[first], result[second] = result[second], result[first]
        return result
    raise ValueError("请输入下方列出的操作")


def edit_group(panel: Panel, state: RotationState) -> str:
    panel.heading("编辑轮换组")
    for group, existing in sorted(state.groups.items()):
        note = " · 自动加入" if group in state.auto_join else ""
        panel.line(f"  {group} · {len(existing)} 个 Home{note}")
    name = panel.read("组名（新建或编辑，空行返回） > ")
    if not name:
        return "已返回配置"
    members = state.groups.get(name, []).copy()
    automatic = name in state.auto_join
    undo: list[tuple[list[str], bool]] = []
    while True:
        panel.heading(f"轮换组 · {name}")
        panel.line(quota_query_status(state.path.parent), "2")
        panel.line("自动加入新 Home · " + ("开启" if automatic else "关闭"))
        names = list_homes()
        available = [home for home in names if home not in members]
        now = time.time()
        panel.line(f"组内成员 · {len(members)}", "1")
        for i, home in enumerate(members, 1):
            panel.home(f"  {i:2}  {home}", state, home, now)
        if available:
            panel.line("未加入成员", "1")
            for i, home in enumerate(available, len(members) + 1):
                panel.home(f"  {i:2}  {home}", state, home, now)
        panel.line("+编号 添加 · -编号 移除（可用逗号批量输入） · a 全部加入", "2")
        panel.line("m3 1 移动 · s1 2 交换 · r 全量重排 · t 自动加入开关", "2")
        panel.line("w+ / w- 周剩余升降 · h+ / h- 5h 剩余升降 · r+ / r- 周刷新近远", "2")
        panel.line("u 撤销 · d 删除组 · Enter 保存 · q 取消", "2")
        raw = panel.read("操作 > ").lower()
        if raw in {"q", "b", "\x1b"}:
            return "已取消编辑"
        if raw == "d":
            if name not in state.groups:
                panel.line("该组尚未保存，无需删除；输入 q 可放弃草稿。", "33")
                continue
            if panel.read(f"输入组名 {name} 确认删除 > ") != name:
                return "已取消删除"
            state.delete_group(name)
            return f"已删除组 · {name}"
        if raw == "u":
            if undo:
                members, automatic = undo.pop()
            else:
                panel.line("暂无可撤销的操作")
            continue
        if not raw:
            if not members:
                panel.line("至少保留一个成员，或用 d 删除组。", "31")
                continue
            state.set_group(name, members, auto_join=automatic)
            return f"已保存组 · {name}"
        try:
            if raw in SORT_MODES:
                updated, missing = sort_members(state.path.parent, members, raw)
                if missing:
                    panel.line(f"{missing} 个 Home 无有效读数，排在末尾")
            elif raw == "r" or raw[0].isdigit():
                order = raw if raw != "r" else panel.read("输入完整顺序（逗号分隔，空行取消） > ")
                if not order:
                    continue
                ordered = members + available
                updated = [ordered[i] for i in _group_numbers(order, len(ordered))]
            elif raw == "t":
                updated = members
            else:
                updated = _edit_members(raw, members, available)
        except ValueError as error:
            panel.line(str(error), "31")
            continue
        if updated != members or raw == "t":
            undo.append((members, automatic))
            members = updated
            if raw == "t":
                automatic = not automatic


def choose_group(panel: Panel, state: RotationState) -> str:
    panel.heading("选择轮换组")
    panel.line(quota_query_status(state.path.parent), "2")
    now = time.time()
    if not state.groups:
        panel.line("  暂无轮换组，请先在选项 3 中创建。", "2")
        if state.selected is None:
            return "暂无轮换组"
    for name, members in sorted(state.groups.items()):
        mark = "* " if name == state.selected else "  "
        print(f"  {mark}{name}  {home_order(state, members, now)}")
    name = panel.read("组名（- 取消选组，空行返回） > ")
    if not name:
        return "已返回配置"
    state.select(None if name == "-" else name)
    return f"已选择组 · {name}" if name != "-" else "已取消选组"


def run_home_picker(home: Path) -> int:
    if not sys.stdin.isatty():
        print("请在交互式终端运行 codex-auto use。", file=sys.stderr)
        return 2
    try:
        panel = Panel()
        state = RotationState(AUTO_DIR)
        selected, notice = select_home(panel, home, state)
    except (EOFError, KeyboardInterrupt):
        print()
    except (OSError, ValueError) as error:
        panel.line(f"读取或保存失败 · {error}", "31")
        return 2
    else:
        if notice.startswith("已切换 Home"):
            name = next((name for name in list_homes() if home_path(name) == selected), None)
            panel.home(notice, state, name, time.time())
        elif notice != "已返回配置":
            print(notice)
    return 0


def recovery_menu(panel: Panel) -> str:
    while True:
        panel.heading("恢复策略")
        panel.line("自动续跑仍需确认中断、目标线程及回合。", "2")
        options = recovery_policy.rows(AUTO_DIR)
        for index, (_, label, status) in enumerate(options, 1):
            panel.row(str(index), label, status)
        choice = panel.read("编号切换，Enter 返回 > ").lower()
        if choice in BACK:
            return "已返回配置"
        if choice in {"1", "2", "3", "4"}:
            recovery_policy.toggle(AUTO_DIR, options[int(choice) - 1][0])


def run_config(home: Path, *, initial_notice: str | None = None) -> int:
    if not sys.stdin.isatty():
        print("请在交互式终端运行 --auto-config。", file=sys.stderr)
        return 2
    panel = Panel()
    notice = initial_notice or "选项保存后，下一次启动生效。"
    try:
        while True:
            try:
                cfg, _, _ = parse_wrapper_args([])
                state = RotationState(AUTO_DIR)
                group = cfg["home_group"] if cfg["home_group"] is not None else state.selected
                panel.heading("配置")
                panel.line(quota_query_status(state.path.parent), "2")
                switch = "开启" if cfg["account_switch"] else "关闭"
                if os.environ.get("CODEX_NO_AUTO_SWITCH") == "1":
                    switch = "关闭（环境变量覆盖）"
                panel.row("1", "自动切号", switch)
                group_label = f"{group}（已失效）" if group and group not in state.groups else group
                panel.row("2", "选择轮换组", group_label or "未选择")
                panel.row("3", "编辑轮换组", "增删成员、排序、自动加入")
                panel.row("4", "清除额度标记", "")
                panel.row("5", "查看 auto 配置", "show")
                current_name = next(
                    (name for name in list_homes() if home_path(name) == home), None
                )
                home_title = "新建、切换或删除 Home"
                home_pad = " " * max(1, 24 - cell_width(home_title))
                panel.home(f"  6  {home_title}{home_pad}{home_label(home)}", state, current_name, time.time())
                align = align_new_home(AUTO_DIR)
                panel.row("7", "新建 Home 自动对齐", "开启" if align else "关闭（手动对齐）")
                panel.row("8", "自动会话同步", sync_settings.status_label(AUTO_DIR))
                panel.line(sync_settings.visibility_notice(), "2")
                panel.row("9", "恢复策略", "Persistent / 子代理")
                if notice.startswith("已切换 Home"):
                    panel.home(notice, state, current_name, time.time())
                else:
                    panel.line(notice, "36")
                panel.line("编号 + Enter 操作  ·  q 退出", "2")
                choice = panel.read().lower()
                if choice in {"q", "0", "\x1b"}:
                    return 0
                if choice == "1":
                    value = not cfg["account_switch"]
                    save_settings({"CODEX_AUTO_ACCOUNT_SWITCH": "1" if value else "0"})
                    notice = f"已保存 · 自动切号{'开启' if value else '关闭'}"
                    if (
                        "CODEX_AUTO_ACCOUNT_SWITCH" in os.environ
                        or os.environ.get("CODEX_NO_AUTO_SWITCH") == "1"
                    ):
                        notice += "（当前环境变量仍有覆盖）"
                elif choice == "2":
                    notice = choose_group(panel, state)
                elif choice == "3":
                    notice = edit_group(panel, state)
                elif choice == "4":
                    panel.line(quota_query_status(state.path.parent), "2")
                    if not state.blocked:
                        notice = "暂无受限 Home"
                        continue
                    for name in state.blocked:
                        panel.home(f"  {name}", state, name, time.time())
                    name = panel.read("要清除标记的 Home 名称（空行返回） > ")
                    if name and name not in state.blocked:
                        raise ValueError("这个 Home 没有额度标记")
                    if name:
                        state.clear_block(name)
                    notice = f"已清除额度标记 · {name}" if name else "已返回配置"
                elif choice in {"5", "?"}:
                    show_config(home, state)
                    panel.pause()
                elif choice == "6":
                    home, notice = select_home(panel, home, state)
                elif choice == "7":
                    set_new_home_alignment(AUTO_DIR, not align)
                    notice = "已关闭新建时自动对齐" if align else "已开启新建时自动对齐"
                elif choice == "8":
                    enabled = sync_settings.toggle(AUTO_DIR)
                    notice = "已开启自动会话同步" if enabled else "已关闭自动会话同步"
                elif choice == "9":
                    notice = recovery_menu(panel)
                elif choice:
                    notice = "请输入菜单编号或 q"
            except (OSError, ValueError) as error:
                panel.line(f"保存或读取失败 · {error}", "31")
                if panel.read("Enter 重试 / q 退出 > ").lower() in {"q", "\x1b"}:
                    return 2
    except (EOFError, KeyboardInterrupt):
        print()
        return 0
