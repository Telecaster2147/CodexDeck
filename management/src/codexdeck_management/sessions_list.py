"""Session listing and category summaries."""

from __future__ import annotations

import argparse
import json

from .sessions_catalog import classified_libraries, library_key, session_catalogs
from .sessions_index import repair_rollout_locations
from .sessions_scope import managed_session_homes
from .sessions_store import CATEGORY_ORDER, ThreadRecord, _truncate, fmt_size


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
