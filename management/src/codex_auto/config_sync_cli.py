"""Preview and explicitly apply changes to shared Home preferences."""

from __future__ import annotations

import argparse
import sys

from . import config_sync
from .config_fields import GROUPS
from .constants import AUTO_DIR
from .homes import DEFAULT_HOME, HOME_NAME

_SYNC_SCOPE = "同步范围为全部受管 Home。选择 presets 组时可能复制私人预设。"


def _groups(value: str) -> tuple[str, ...]:
    groups = tuple(part.strip() for part in value.split(","))
    if any(group not in GROUPS for group in groups):
        raise argparse.ArgumentTypeError(f"请选择配置组 {', '.join(GROUPS)}")
    return tuple(dict.fromkeys(groups))


def _resolution(value: str) -> tuple[str, str]:
    field, separator, home = value.partition("=")
    if not separator or not field or any(char.isspace() for char in field) or (
        home != DEFAULT_HOME and not HOME_NAME.fullmatch(home)
    ):
        raise argparse.ArgumentTypeError("请使用 FIELD=HOME 指定字段和来源 Home 名称")
    return field, home


def _print_plan(plan: config_sync.Plan, groups: tuple[str, ...], execute: bool) -> None:
    mode = "已执行" if execute else "预览"
    print(f"配置同步 · {mode} · {', '.join(groups)} · {len(plan.homes)} 个 Home")
    if not plan.changes:
        print("没有可同步的字段。")
    if plan.baseline_changed:
        print("已记录同步基线。" if execute else "将记录同步基线。")
    for home, fields in sorted(plan.changes.items()):
        for field, value in sorted(fields.items()):
            action = "删除" if value is None else "设置"
            source = f" · 来源 {plan.sources[field]}" if field in plan.sources else ""
            print(f"  {home} · {action} {field}{source}")
    for field, homes in sorted(plan.conflicts.items()):
        deletions = plan.deletions.get(field, ())
        candidates = ", ".join(f"{home}（删除）" if home in deletions else home for home in homes)
        print(f"  冲突未同步 · {field} · 可选来源 {candidates}")
    if plan.conflicts:
        print("使用 --resolve FIELD=HOME 指定冲突来源。")
    if not execute:
        print("使用 -e 执行。")


def run_config_sync(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="codex-a config-sync", description="在受管 Home 之间同步所选配置组，默认预览",
        epilog=_SYNC_SCOPE, allow_abbrev=False,
    )
    parser.add_argument("-e", "--execute", action="store_true", help="执行同步或保存自动同步设置")
    parser.add_argument(
        "--groups", type=_groups, metavar="GROUPS",
        help=f"逗号分隔的配置组。可选 {', '.join(GROUPS)}，默认使用保存的组",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--resolve", type=_resolution, action="append", default=[], metavar="FIELD=HOME",
        help="指定冲突来源 Home，可重复",
    )
    mode.add_argument("--auto", choices=("on", "off"), help="与 -e 一起保存自动同步设置")
    args = parser.parse_args(argv)
    if args.auto and not args.execute:
        parser.error("--auto 需配合 -e 使用")
    resolutions = dict(args.resolve)
    if any(resolutions[field] != home for field, home in args.resolve):
        parser.error("每个字段只能指定一个来源 Home")

    try:
        _, saved_groups = config_sync.preferences(AUTO_DIR)
        groups = args.groups or saved_groups
        if args.auto:
            enabled = args.auto == "on"
            config_sync.save_preferences(AUTO_DIR, enabled, groups)
            print(f"自动配置同步已{'开启' if enabled else '关闭'} · {', '.join(groups)}")
            if enabled:
                print(_SYNC_SCOPE)
            return 0
        plan = config_sync.preview(AUTO_DIR, groups, resolutions)
        if args.execute and (plan.changes or plan.baseline_changed):
            config_sync.apply(plan)
    except (OSError, RuntimeError, ValueError):
        print("[codex-auto] 配置同步失败，请检查所选配置组、Home 和冲突来源。", file=sys.stderr)
        return 2
    _print_plan(plan, groups, args.execute)
    return 0
