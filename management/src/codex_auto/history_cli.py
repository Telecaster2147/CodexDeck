"""Shared CLI for explicit history maintenance, locking only during writes."""

import json
from dataclasses import astuple
from hashlib import sha256
from uuid import UUID

from .history_plan import plan
from .history_space import MIB, inventory
from .history_tx import describe_target, evict_batch, execute_restore, plan_restore


def register(sub, api):
    for name, label in (
        ("history-stats", "统计分页数据库与图片体积"),
        ("prune-history", "清理已验证的冷历史副本，保留主 Home 与最新副本"),
        ("restore-history", "为指定 Home 恢复缺失的分页历史"),
    ):
        cmd = sub.add_parser(name, help=label, description=label)
        cmd.add_argument("--json", action="store_true")
        cmd.add_argument("--thread", type=lambda value: str(UUID(value)), required=name == "restore-history")
        if name != "history-stats":
            cmd.add_argument("-e", "--execute", action="store_true", help="写入，默认仅预览")
            cmd.add_argument("--expected-history", help="仅执行与预览签名一致的方案")
        if name == "prune-history":
            cmd.add_argument("--min-mib", type=int, default=32, help="单线程最低体积，默认 32 MiB")
            cmd.add_argument("--hours", type=int, default=24, help="正文至少静置多少小时，默认 24")
        cmd.set_defaults(func=lambda args: run(api, args), history_command=True)


def _confirm(args, items):
    entries = []
    for row, donor, path, stamp, peers, identities, images in items:
        entries.append((astuple(row), astuple(donor), path, stamp, sorted(peers), sorted(identities.items()), images))
    scope = (args.command, args.codex_home if args.history_selected else None, args.thread,
             getattr(args, "min_mib", None), getattr(args, "hours", None))
    payload = json.dumps((scope, sorted(entries)), default=str, separators=(",", ":"))
    signature = sha256(payload.encode()).hexdigest()
    expected = getattr(args, "expected_history", None)
    if args.execute and expected is not None and expected != signature:
        raise ValueError("分页历史确认范围发生变化，请重新预览")
    return signature


def run(api, args):
    selected = args.codex_home if args.history_selected else None
    homes = api.managed_session_homes()
    if selected and selected not in homes:
        raise ValueError("请指定受管理的 Home")
    if args.command == "restore-history" and not selected:
        raise ValueError("请用 --codex-home 明确指定恢复目标")
    if args.command == "history-stats" and selected:
        homes = [selected]
    records, totals = inventory(api, homes, args.thread)
    failed = False
    data = {"action": args.command}
    if args.command == "history-stats":
        data.update(homes=totals, item_bytes=sum(r.size for r in records),
                    image_bytes=sum(r.images for r in records))
        threads = {}
        for r in records:
            entry = threads.setdefault(r.tid, dict(thread=r.tid, copies=0, bytes=0, image_bytes=0))
            entry["copies"] += 1
            entry["bytes"] += r.size
            entry["image_bytes"] += r.images
        data["threads"] = sorted(threads.values(), key=lambda t: -t["bytes"])
        if not args.json:
            for h in totals:
                print(f"{h['home']} · {h['db']} {h['bytes']/MIB:.1f} MiB · 图片 {h['image_bytes']/MIB:.1f} MiB")
            print(f"记录 {data['item_bytes']/MIB:.1f} MiB · 其中图片 {data['image_bytes']/MIB:.1f} MiB")
            for t in data["threads"][:10]:
                print(f"{t['thread']} · {t['copies']} 份 · {t['bytes']/MIB:.1f} MiB")
    elif args.command == "restore-history":
        info, item = plan_restore(api, selected, args.thread, homes, records)
        data.update(info, execute=args.execute, signature=_confirm(args, [item]))
        if args.execute:
            execute_restore(api, item)
        data["committed"] = args.execute
        if not args.json:
            mode = "已恢复" if args.execute else "预览"
            print(f"{mode} · {info['source']} → {info['home']} · {info['thread']} · {info['bytes']/MIB:.1f} MiB")
    else:
        if args.min_mib < 0 or args.hours < 0:
            raise ValueError("体积和冷却小时数不能为负")
        plans, skipped = plan(api, homes, records, selected=selected,
                              min_mib=args.min_mib, hours=args.hours)
        data["signature"] = _confirm(args, plans)
        if args.execute:
            targets, compactions = evict_batch(api, plans)
            failed = any(t.get("error") for t in targets) or any(c["warning"] for c in compactions)
        else:
            targets, compactions = [describe_target(item) for item in plans], []
        data.update(execute=args.execute, targets=targets, skipped=skipped, compactions=compactions,
                    item_bytes=sum(t["bytes"] for t in targets),
                    saved_bytes=sum(c["saved_bytes"] or 0 for c in compactions))
        if not args.json:
            print("执行 · 只清分页副本" if args.execute else "预览 · 恢复前直接读取这些 Home 的分页可能为空")
            for t in targets:
                print(f"{t['home']} · {t['thread']} · {t['bytes']/MIB:.1f} MiB · 保留 {t['keep']}",
                      t.get("error") or ("已提交" if t.get("committed") else ""))
            for t in skipped:
                print(f"跳过 {t['home']} · {t['thread']} · {t['reason']}")
            if args.execute:
                for c in compactions:
                    if c["warning"]:
                        print(f"{c['home']} · {c['db']} · {c['warning']}")
                print(f"磁盘净回收 {data['saved_bytes']/MIB:.1f} MiB")
            else:
                print(f"候选 {len(targets)} 份 · 记录 {data['item_bytes']/MIB:.1f} MiB · 以执行后实际回收为准")
    if args.json:
        print(json.dumps(data, ensure_ascii=False))
    return int(failed)
