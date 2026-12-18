"""Session listing and category summaries."""

from __future__ import annotations

import argparse
import json

from .sessions_catalog import (
    classified_libraries,
    collect_descendant_subagents,
    library_key,
    session_catalogs,
)
from .sessions_index import repair_rollout_locations
from .sessions_scope import managed_session_homes, related_homes
from .sessions_store import (
    CATEGORY_LABELS,
    CATEGORY_ORDER,
    ThreadRecord,
    _truncate,
    fmt_size,
    fmt_ts,
)


def _category_counts(records: list[ThreadRecord], *, empty: bool = False) -> dict[str, dict[str, int]]:
    stats: dict[str, dict[str, int]] = {
        cat: {"count": 0, "bytes": 0} for cat in CATEGORY_ORDER if (cat == "empty") == empty
    }
    for rec in records:
        stats[rec.category]["count"] += 1
        stats[rec.category]["bytes"] += rec.rollout_size
    return stats


def _listed(records, args):
    only_empty = args.category == "empty"
    return [row for row in records if (row.category == "empty") == only_empty]


def cmd_list_homes(args: argparse.Namespace) -> int:
    homes = list(dict.fromkeys([args.codex_home, *managed_session_homes()]))
    rows = []
    physical = {}
    catalogs = session_catalogs(homes)
    libraries, empty_paths = classified_libraries(homes, catalogs)
    for files in {library_key(h): catalogs[h] for h in homes}.values():
        for paths in files.values():
            for path, _ in paths:
                if (path.resolve() in empty_paths) != (args.category == "empty"):
                    continue
                stat = path.stat()
                physical[(stat.st_dev, stat.st_ino)] = stat.st_size
    for home in homes:
        files = catalogs[home]
        records = libraries[home][1] if home in libraries else []
        indexed = {rec.id for rec in records}
        records = _listed(records, args)
        visible = records
        if args.main:
            visible = [rec for rec in visible if rec.category in {"main", "subagent"}]
        elif args.category:
            visible = [rec for rec in visible if rec.category == args.category]
        rows.append({
            "codex_home": str(home), "total": len(records),
            "summary": _category_counts(records, empty=args.category == "empty"),
            "missing_indexes": sum(
                any(path.resolve() in empty_paths for path, _ in files[tid]) == (args.category == "empty")
                for tid in files.keys() - indexed
            ),
            "stale_locations": repair_rollout_locations(home, execute=False, catalog=files),
            "ghosts": sum(rec.category == "ghost" for rec in records),
            "sessions": [rec.to_dict() for rec in visible] if args.json or args.all or args.main or args.category else [],
        })
    if args.json:
        print(json.dumps({"homes": rows, "unique_rollouts": len(physical),
                          "unique_rollout_bytes": sum(physical.values())}, ensure_ascii=False, indent=2))
    else:
        print(f"会话文件去重合计：{len(physical)} 个 · {fmt_size(sum(physical.values()))}")
        for row in rows:
            print(f"  {row['codex_home']} · {row['total']} 条 · 缺索引 {row['missing_indexes']}"
                  f" · 旧路径或归档状态 {row['stale_locations']} · 幽灵 {row['ghosts']}")
            for rec in row["sessions"]:
                suffix = " · 保护中" if rec["category"] == "empty" and rec["protected"] else ""
                print(f"    [{rec['category']}] {rec['id']}  {rec['name'] or _truncate(rec['title'], 40)}{suffix}")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    if args.all_homes:
        return cmd_list_homes(args)
    homes = related_homes(args.codex_home)
    libraries, _ = classified_libraries(homes, session_catalogs(homes))
    if args.codex_home not in libraries:
        raise FileNotFoundError(f"在 {args.codex_home} 中未找到 state_*.sqlite")
    state_db, records, children_map, _parents = libraries[args.codex_home]
    records = _listed(records, args)
    by_id = {r.id: r for r in records}
    stats = _category_counts(records, empty=args.category == "empty")

    if args.json:
        filtered = records
        if args.main:
            filtered = [r for r in records if r.category in {"main", "subagent"}]
        elif args.category:
            filtered = [r for r in records if r.category == args.category]
        payload = {
            "codex_home": str(args.codex_home),
            "state_db": str(state_db),
            "total": len(records),
            "summary": stats,
            "sessions": [r.to_dict() for r in filtered],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    print(f"Codex 目录：{args.codex_home}  (DB: {state_db.name}, 共 {len(records)} 条会话)")
    print("─" * 76)
    print(f"{'分类':<28} {'数量':>6}  {'Rollout 占用':>12}")
    for cat in stats:
        c = stats[cat]["count"]
        b = stats[cat]["bytes"]
        if c == 0 and cat == "other":
            continue
        print(f"  {CATEGORY_LABELS[cat]:<26} {c:>6}  {fmt_size(b):>12}")

    # Show active main sessions + their active subagents
    if not args.category or args.category in {"main", "subagent"} or args.main:
        mains = [r for r in records if r.category == "main"]
        print("\n[在用主会话与活跃 Subagents]")
        if not mains:
            print("  (无在用主会话)")
        for m in mains:
            subs = collect_descendant_subagents(m.id, by_id, children_map)
            sub_bytes = sum(s.rollout_size for _, s in subs)
            pin_mark = " ★" if m.is_pinned else ""
            print(
                f"  • {m.name or '(未命名)':<14}{pin_mark}  {m.id[:12]}  "
                f"{fmt_size(m.rollout_size):>9}  subagents={len(subs):<2} ({fmt_size(sub_bytes)})  "
                f"{fmt_ts(m.updated_at)}  {m.cwd}"
            )
            if args.main or args.all or args.category == "subagent":
                for depth, sub in subs:
                    indent = "    " + "  " * depth
                    nick = sub.agent_nickname or "-"
                    role = sub.agent_role or "-"
                    print(
                        f"{indent}↳ {sub.id[:12]}  [{nick}/{role}]  "
                        f"{fmt_size(sub.rollout_size):>9}  {fmt_ts(sub.updated_at)}  "
                        f"{_truncate(sub.title, 44)}"
                    )

    if args.category and args.category not in {"main"}:
        cat_rows = [r for r in records if r.category == args.category]
        print(f"\n[{CATEGORY_LABELS[args.category]}] 共 {len(cat_rows)} 条")
        for rec in cat_rows:
            extra = f"  deps={','.join(rec.fork_protected_by)}" if rec.fork_protected_by else ""
            if rec.category == "empty":
                extra = "  保护中" if rec.protected else "  已满 24 小时"
            print(
                f"  {rec.id[:12]}  name={rec.name or '-':<12}  "
                f"{fmt_size(rec.rollout_size):>9}  {fmt_ts(rec.updated_at)}{extra}  "
                f"{_truncate(rec.title, 42)}"
            )
    elif args.all:
        for cat in ("fork_ancestor", "ghost", "sidechat", "review", "archived", "other"):
            cat_rows = [r for r in records if r.category == cat]
            if not cat_rows:
                continue
            print(f"\n[{CATEGORY_LABELS[cat]}] 共 {len(cat_rows)} 条")
            for rec in cat_rows:
                extra = f"  deps={','.join(rec.fork_protected_by)}" if rec.fork_protected_by else ""
                print(
                    f"  {rec.id[:12]}  name={rec.name or '-':<12}  "
                    f"{fmt_size(rec.rollout_size):>9}  {fmt_ts(rec.updated_at)}{extra}  "
                    f"{_truncate(rec.title, 42)}"
                )
    else:
        fork_ancs = [r for r in records if r.category == "fork_ancestor"]
        if fork_ancs:
            print(f"\n[受 Fork 链保护的归档祖先] 共 {len(fork_ancs)} 条（被在用主会话引用，自动跳过清理）")
            for rec in fork_ancs:
                print(
                    f"  {rec.id[:12]}  name={rec.name or '-':<12}  "
                    f"{fmt_size(rec.rollout_size):>9}  被引用自: {', '.join(rec.fork_protected_by)}"
                )
        ghosts = [r for r in records if r.category == "ghost"]
        if ghosts:
            print(f"\n[缺文件幽灵会话] 共 {len(ghosts)} 条")
            for rec in ghosts:
                print(
                    f"  {rec.id[:12]}  name={rec.name or '-':<12}  "
                    f"updated={fmt_ts(rec.updated_at)}  cwd={rec.cwd or '-'}  "
                    f"title={_truncate(rec.title, 36)}"
                )
        print(
            "\n提示：使用 --main 查看主会话及 subagent 树，--category <分类> 或 --all 查看常规明细，空会话单独使用 --category empty。"
        )
    return 0
