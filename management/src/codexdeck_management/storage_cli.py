"""Explicit storage analysis and log-only maintenance commands."""

import json
import sys

from . import storage_report as report
from .session.store import fmt_size

LABELS = {
    "state": "状态与索引", "history": "分页历史", "logs": "日志", "installs": "安装文件",
    "plugin_tree": "插件工作树", "plugins": "插件缓存", "images": "生成图片",
    "sessions": "会话正文", "archives": "归档会话", "other": "其他",
}


def register(sub):
    storage = sub.add_parser("storage", help="只读分析全部受管 Home 的存储占用及候选收益")
    logs = sub.add_parser("vacuum-logs", help="预览或压缩一个空闲 Home 的日志库")
    logs.add_argument("--home", required=True, metavar="NAME", help="受管 Home 名称，主 Home 用 .codex")
    logs.add_argument("-e", "--execute", action="store_true", help="使用预览签名确认执行")
    logs.add_argument("--expect", metavar="TOKEN", help="同一目标的日志压缩预览签名")
    for parser in (storage, logs):
        parser.add_argument("--json", action="store_true")
        parser.set_defaults(func=run, storage_command=True)


def _summary(data):
    print(f"{data['homes']} 个 Home · 分配 {fmt_size(data['bytes'])} · 跳过 {data['warnings']} 项")
    for key, size in sorted(data["categories"].items(), key=lambda item: -item[1]):
        print(f"  {LABELS[key]} {fmt_size(size)}")
    for key, name in (("dedup", "安装文件预计回收"), ("history", "冷分页候选记录体积")):
        size = data[key]
        print(name, fmt_size(size) if size is not None else "无法确认")
    print(f"满足压缩条件的日志库 {data['eligible_logs']} 个 · 空闲页约 {fmt_size(data['log_estimate'])}")
    for row in data["logs"]:
        _row(row)


def _row(row):
    label = report.reason(row["status"])
    print(f"{row['home']} · 日志库 {fmt_size(row['bytes'])} · {label}", end="")
    if row["status"] == "ready":
        print(f" · 空闲页约 {fmt_size(row['estimated_reclaim'])}")
    else:
        print()


def run(args):
    try:
        if args.command == "storage":
            data = report.analyze()
        elif args.execute:
            result = report.execute(args.home, args.expect)
            data = dict(home=args.home, **result)
        else:
            data = report.preview(args.home)
    except (OSError, RuntimeError, ValueError) as exc:
        code = str(exc) if str(exc) in report.REASONS else "unverified"
        if args.json:
            print(json.dumps({"error": code}))
        else:
            print("操作未完成 · " + report.reason(code), file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(data, ensure_ascii=False))
    elif args.command == "storage":
        _summary(data)
    elif args.execute:
        print(f"{args.home} · 实际净回收 {data['saved']} B")
    else:
        _row(data)
        if "token" in data:
            print("仅预览 · 确认执行需附加 -e --expect " + data["token"])
    return 0
