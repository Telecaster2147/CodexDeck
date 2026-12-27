"""Read-only display of codex-auto settings."""

from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import TextIO

from .cli import align_new_home, load_settings, parse_wrapper_args, resolve_real_codex
from .constants import AUTO_DIR, config_directory
from .home_wake import load_snapshots
from .homes import DEFAULT_HOME, active_home, home_label, home_path
from .plans import plan_label
from .quota_view import QuotaRow, QuotaView, quota_batch, quota_row, read_quota
from .rotation import ROTATION_OVERRIDES, RotationState, rotation_blocker
from .sync_settings import status_label

_OVERRIDES = {
    "CODEX_HOME",
    "CODEX_AUTO_DIR",
    "CODEX_NO_AUTO_SWITCH",
    "CODEX_AUTO_ACCOUNT_SWITCH",
    "CODEX_AUTO_HOME_GROUP",
    "CODEX_AUTO_BIN",
    *ROTATION_OVERRIDES,
}


def terminal_style(text: str, style: str, *, stream: TextIO | None = None) -> str:
    stream = sys.stdout if stream is None else stream
    color = stream.isatty() and "NO_COLOR" not in os.environ and os.environ.get("TERM") != "dumb"
    return f"\033[{style}m{text}\033[0m" if color and style else text


def quota_query_status(directory: Path) -> str:
    """Describe the batch once, independently of each Home's reset time."""
    batch = quota_batch(directory)
    try:
        stamp = datetime.fromtimestamp(batch["finished_at"]).astimezone()
        scope = {"all": "全部 Home", "rotation": "轮换组复查", "selected": "所选 Home"}.get(
            batch["scope"], "额度查询",
        )
        interrupted = " · 已中断" if batch.get("interrupted") is True else ""
        return (
            f"上次额度查询 · {stamp:%m-%d %H:%M:%S %Z}"
            f" · {scope} · 已确认 {batch['confirmed']}/{batch['total']}{interrupted}"
        )
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        pass
    try:
        saved = load_snapshots(directory)
        latest = max(
            (entry["checked_at"] for entry in saved.values()
             if isinstance(entry, dict) and type(entry.get("checked_at")) is int),
            default=0,
        )
        if latest > 0:
            stamp = datetime.fromtimestamp(latest).astimezone()
            return f"最近额度快照 · {stamp:%m-%d %H:%M:%S %Z} · 批次时间未知"
    except (OSError, ValueError, OverflowError):
        pass
    return "上次额度查询 · 暂无记录"


def render_quota_totals(view: QuotaView, *, label: str = "剩余额度合计") -> str:
    parts = [label]
    for period, total in (("5h", view.short), ("周", view.week)):
        applicable = total.total - total.not_applicable
        remaining = "未知" if total.remaining is None else f"{total.remaining}%"
        if total.not_applicable and not applicable:
            parts.append(f"{period} 不适用")
        else:
            excluded = f" · {total.not_applicable} 不适用" if total.not_applicable else ""
            parts.append(f"{period} {remaining}（{total.confirmed}/{applicable}{excluded}）")
    if view.group:
        parts.append(f"组 {view.group}")
    if not view.rotation_enabled:
        parts.append("自动轮换关闭")
    return terminal_style(" · ".join(parts), "1;36")


def format_quota_row(
    row: QuotaRow, now: float, *, confirmed: bool = True, color: bool = True,
    stream: TextIO | None = None,
) -> str:
    status = row.status
    resets = []
    if confirmed:
        for label, remaining, reset in (
            ("5h 刷新", row.short, row.short_reset), ("周刷新", row.week, row.week_reset),
        ):
            if remaining is None or reset is None or reset <= now:
                continue
            stamp = datetime.fromtimestamp(reset).astimezone().strftime("%m-%d %H:%M %Z")
            if reset == row.blocked_until:
                status = status.removesuffix(f" · 刷新 {stamp}")
            resets.append(f"{label} {stamp}")
    parts = [status, *resets]
    windows = (row.short, row.week) if confirmed else (row.previous_short, row.previous_week)
    for label, remaining in zip(("5h", "周"), windows, strict=True):
        if remaining is not None:
            parts.append(f"{label} 剩 {remaining}%")
    for period, applicable in (("5h", row.short_applicable), ("周", row.week_applicable)):
        if applicable is False:
            parts.append(f"{period} 不适用")
    for window in row.other_windows:
        remaining = window.remaining if confirmed else window.previous_remaining
        if remaining is not None:
            if window.reset is not None and window.reset > now and confirmed:
                stamp = datetime.fromtimestamp(window.reset).astimezone().strftime("%m-%d %H:%M %Z")
                parts.append(f"{window.label} 刷新 {stamp}")
            parts.append(f"{window.label} 剩 {remaining}%")
        else:
            parts.append(f"{window.label} 未知")
    if row.plan_type is not None:
        parts.append(f"套餐 {plan_label(row.plan_type)}")
    if (not confirmed or (row.plan_type is not None and row.stale)) and row.checked_at is not None:
        stamp = datetime.fromtimestamp(row.checked_at).astimezone().strftime("%m-%d %H:%M %Z")
        parts.append(f"旧值 · {stamp}")
    if row.duplicate_account:
        parts.append("疑似与其他 Home 使用同一账号")
    style = "2" if not confirmed else "32" if row.available else "31"
    text = f"[{' · '.join(parts)}]"
    return terminal_style(text, style, stream=stream) if color else text


def home_indicator(
    state: RotationState, name: str | None, now: float, *,
    color: bool = True, stream: TextIO | None = None,
) -> str:
    if name is None:
        return terminal_style("[未管理]", "2", stream=stream) if color else "[未管理]"
    try:
        saved = load_snapshots(state.path.parent)
    except (OSError, ValueError):
        saved = {}
    row = quota_row(
        state, name, now, saved.get(name), exists=state.status(name, now) != "目录缺失",
        in_scope=False,
    )
    return format_quota_row(row, now, color=color, stream=stream)


def home_order(state: RotationState, members: list[str], now: float) -> str:
    return " → ".join(f"{name} {home_indicator(state, name, now)}" for name in members)


def _print_home_rows(view: QuotaView, current_name: str | None, now: float) -> None:
    for row in view.rows:
        current = " · 当前" if row.name == current_name else ""
        print(f"  {row.name} {format_quota_row(row, now)}{current}")


def show_config(
    home: Path, state: RotationState | None = None, *, versions: bool = False,
) -> None:
    from .config_sync import preferences
    from .recovery_policy import rows as recovery_rows

    cfg, _, _ = parse_wrapper_args([])
    state = state or RotationState()
    sync_enabled, sync_groups = preferences(state.path.parent)
    group = cfg["home_group"] if cfg["home_group"] is not None else state.selected
    members = state.groups.get(group, []) if group else []
    blocker = rotation_blocker(home, cfg["account_switch"], members)
    try:
        binary = resolve_real_codex(cfg["codex_bin"])
    except FileNotFoundError:
        binary = None
    now = time.time()
    view = read_quota(state=state, now=now)
    default_path = home_path(DEFAULT_HOME)
    homes = {row.name: home_path(row.name) for row in view.rows if row.exists}
    current_name = DEFAULT_HOME if home == default_path else next(
        (name for name, path in homes.items() if path == home), None
    )
    if current_name == DEFAULT_HOME and not home.is_dir():
        current_status = terminal_style("[主 Home · 目录缺失]", "31")
    else:
        current_status = home_indicator(state, current_name, now)
    order = home_order(state, members, now)
    print("codex-auto")
    for label, value in (
        ("当前 Home", f"{home_label(home)} {current_status}"),
        ("配置目录", config_directory(AUTO_DIR)),
        ("状态目录", AUTO_DIR),
        ("原生 Codex", binary or "未找到"),
        ("新建 Home 自动对齐", "开启" if align_new_home(state.path.parent) else "关闭（手动对齐）"),
        ("自动会话同步", status_label(state.path.parent)),
        ("自动配置同步", "开启" if sync_enabled else "关闭"),
        ("同步配置组", ", ".join(sync_groups)),
        *((label, value) for _, label, value in recovery_rows(state.path.parent)),
        ("自动切号开关", "开启" if cfg["account_switch"] else "关闭"),
        ("轮换状态", f"未启用（{blocker}）" if blocker else "就绪（本地交互会话）"),
        ("轮换组", view.issue or group or "未选择"),
        ("轮换顺序", order or "未设置"),
        ("环境覆盖", ", ".join(sorted(_OVERRIDES.intersection(os.environ))) or "无"),
    ):
        print(f"  {label}  {value}")
    if versions:
        from .version_diagnostics import version_rows

        for label, value in version_rows(home, binary):
            print(f"  {label}  {value}")
    print("\nHome 状态")
    print(f"  {quota_query_status(state.path.parent)}")
    _print_home_rows(view, current_name, now)


def run_list(args: list[str]) -> int:
    argparse.ArgumentParser(
        prog="codex-auto list", description="列出 Home 和本地额度状态"
    ).parse_args(args)
    try:
        home = active_home(load_settings())
        state = RotationState()
        now = time.time()
        view = read_quota(state=state, now=now)
        current_name = next(
            (row.name for row in view.rows if row.exists and home_path(row.name) == home), None,
        )
        print(f"  {quota_query_status(state.path.parent)}")
        if view.issue:
            print(f"[codex-auto] {view.issue}", file=sys.stderr)
        _print_home_rows(view, current_name, now)
        print(f"  {render_quota_totals(view)}")
    except (OSError, ValueError) as error:
        print(f"[codex-auto] {error}", file=sys.stderr)
        return 2
    return 0


def run_show(args: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="codex-auto show", description="查看 codex-auto 当前配置"
    )
    parser.add_argument("--versions", action="store_true", help="查询原生 CLI 和本地 daemon 版本")
    options = parser.parse_args(args)
    try:
        show_config(active_home(load_settings()), versions=options.versions)
    except (OSError, ValueError) as error:
        print(f"[codex-auto] {error}", file=sys.stderr)
        return 2
    return 0
