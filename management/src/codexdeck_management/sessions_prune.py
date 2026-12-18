"""Scoped prune plans and explicit deletion commands."""

from __future__ import annotations

import argparse
import io
import json
import sys
from contextlib import redirect_stdout

from .sessions_catalog import load_sessions, read_libraries, session_catalogs, session_files
from .sessions_delete_guard import check_approval
from .sessions_deletion import execute_thread_deletions
from .sessions_scope import prune_scopes, related_homes, require_idle_homes
from .sessions_store import (
    ATOMIC_COMMANDS,
    CATEGORY_LABELS,
    DEFAULT_PRUNE_CATEGORIES,
    ThreadRecord,
    _truncate,
    fmt_size,
    fmt_ts,
    resolve_codex_bin,
)
from .sessions_targets import filter_shared_targets, recheck_deletion


def run_prune_all(args: argparse.Namespace) -> int:
    scopes = prune_scopes(args.codex_home)
    if args.execute:
        require_idle_homes(list(dict.fromkeys(home for scope in scopes for home in related_homes(scope))))
        if (approved := getattr(args, "approved_targets", None)) is not None:
            if approved.keys() != {str(scope) for scope in scopes}:
                raise RuntimeError("清理的 Home 范围已变化，请重新预览。")
            if args.command == "prune":
                categories = ("review", "sidechat", "archived") if args.no_ghosts else DEFAULT_PRUNE_CATEGORIES
            else:
                categories = (ATOMIC_COMMANDS[args.command][0],)
            for scope in scopes:
                probe = argparse.Namespace(**{**vars(args), "codex_home": scope, "json": True})
                plan_prune(probe, args.command, categories)
    if len(scopes) == 1:
        return args.func(argparse.Namespace(**{**vars(args), "codex_home": scopes[0]}))
    results = []
    status = 0
    for home in scopes:
        scoped = argparse.Namespace(**{**vars(args), "codex_home": home})
        if args.json:
            output = io.StringIO()
            with redirect_stdout(output):
                code = args.func(scoped)
            results.append(json.loads(output.getvalue()))
        else:
            print(f"\n清理范围：{home}")
            code = args.func(scoped)
        status = max(status, code)
    if args.json:
        count = "deleted" if args.execute else "target_count"
        print(json.dumps({
            "mode": "execute" if args.execute else "dry-run",
            "action": args.command,
            count: sum(result[count] for result in results),
            "affected_homes": list(dict.fromkeys(
                home for result in results for home in result.get("affected_homes", [result["codex_home"]])
            )),
            "libraries": results,
        }, ensure_ascii=False, indent=2))
    elif not scopes:
        print("没有可清理的 Home 数据库。")
    return status


def plan_prune(args: argparse.Namespace, action: str, categories: tuple[str, ...]):
    if action == "prune-empty":
        from . import sessions_empty

        state_db, records, targets = sessions_empty.plan(args)
    else:
        home = args.codex_home
        homes = related_homes(home)
        catalog = session_files(home)
        local = load_sessions(home, catalog=catalog)
        state_db, records, _children, _parents = local
        cat_set = set(categories)
        candidates = {rec.id: rec for rec in records if rec.category in cat_set and not rec.protected}
        catalogs = libraries = None
        if args.prune_all or candidates:
            catalogs = session_catalogs(homes, seed={home: catalog})
            libraries = {home: local, **read_libraries(homes[1:], catalogs)}
        if args.prune_all:
            for peer in homes[1:]:
                if peer not in libraries:
                    continue
                _, peer_records, _, _ = libraries[peer]
                for rec in peer_records:
                    if rec.category in cat_set and not rec.protected:
                        existing = candidates.get(rec.id)
                        if existing is None or (not existing.rollout_exists and rec.rollout_exists):
                            candidates[rec.id] = rec
        targets = list(candidates.values())
        targets = filter_shared_targets(args, targets, scope=(homes, catalogs, libraries))
    check_approval(args, args.codex_home, targets)
    return state_db, records, targets


def _run_prune(
    args: argparse.Namespace,
    action: str,
    categories: tuple[str, ...],
    desc: str,
) -> int:
    state_db, records, targets = plan_prune(args, action, categories)
    protected_mains = [r for r in records if r.category == "main"]
    protected_subs = [r for r in records if r.category == "subagent" and r.protected]
    protected_forks = [r for r in records if r.category == "fork_ancestor"]

    by_cat: dict[str, list[ThreadRecord]] = {c: [] for c in categories}
    for rec in targets:
        by_cat[rec.category].append(rec)

    total_bytes = sum(r.rollout_size for r in targets)
    mode = "执行" if args.execute else "预览（零修改）"

    if not args.execute:
        if args.json:
            print(
                json.dumps(
                    {
                        "mode": "dry-run",
                        "action": action,
                        "codex_home": str(args.codex_home),
                        "target_count": len(targets),
                        "affected_homes": args.affected_homes,
                        "skipped_shared": args.skipped_shared,
                        "target_bytes": total_bytes,
                        "by_category": {
                            c: {
                                "count": len(items),
                                "bytes": sum(i.rollout_size for i in items),
                            }
                            for c, items in by_cat.items()
                        },
                        "protected": {
                            "main": len(protected_mains),
                            "active_subagents": len(protected_subs),
                            "fork_ancestors": len(protected_forks),
                        },
                        "targets": [r.to_dict() for r in targets],
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0

        print(f"模式：{mode}  |  指令：{action}（{desc}）")
        print(f"目标目录：{args.codex_home}")
        fork_note = f" + {len(protected_forks)} 个 fork 链祖先" if protected_forks else ""
        print(
            f"本次保留：{len(protected_mains)} 个未归档主会话 + "
            f"{len(protected_subs)} 个关联子代理{fork_note}（非运行状态统计）"
        )
        print("─" * 76)
        for c in categories:
            items = by_cat[c]
            print(
                f"  待删除 {CATEGORY_LABELS[c]:<24}: {len(items):>5} 条  "
                f"({fmt_size(sum(i.rollout_size for i in items))})"
            )
        print(f"  合计待删除{'':<21}: {len(targets):>5} 条  ({fmt_size(total_bytes)})")
        if targets:
            preview_n = min(len(targets), 12)
            print(f"\n前 {preview_n} 条样本：")
            for rec in targets[:preview_n]:
                print(
                    f"  [{rec.category:<8}] {rec.id[:12]}  name={rec.name or '-':<10}  "
                    f"{fmt_size(rec.rollout_size):>9}  {fmt_ts(rec.updated_at)}  "
                    f"{_truncate(rec.title, 36)}"
                )
            if len(targets) > preview_n:
                print(f"  ... 其余 {len(targets) - preview_n} 条略")
            print(f"\n仅预览；确认无误后执行：codex-sessions {action} -e")
        else:
            print("\n没有需要清理的目标会话。")
        return 0

    # Execute deletion
    if action == "prune-empty":
        from . import sessions_empty

        result = sessions_empty.execute(args, targets)
    else:
        codex_bin = resolve_codex_bin(args.codex_bin, args.codex_home)
        result = execute_thread_deletions(
            args.codex_home, state_db, codex_bin, action, targets, json_mode=args.json,
            before_commit=lambda: recheck_deletion(args, targets),
        )
    result["skipped_shared"] = args.skipped_shared
    if args.json:
        print(
            json.dumps(
                {
                    "mode": "execute",
                    "action": action,
                    "codex_home": str(args.codex_home),
                    **result,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0 if not result["failed"] else 1

    print(f"模式：{mode}  |  指令：{action}（{desc}）")
    if result["deleted"] == 0 and not result["failed"]:
        print("没有需要清理的目标会话。")
        return 0
    if "shared_deleted" in result:
        print(f"已完成共享清理：{result['shared_deleted']} 条，已同步各 Home 索引。")
    else:
        print(f"已完成删除：{result['deleted']} 条（RPC {result['rpc_deleted']}，"
              f"级联 {result['cascaded_skipped']}，本地补齐 {result['fallback_deleted']}）")
    if result["failed"]:
        print(f"失败 {len(result['failed'])} 条：", file=sys.stderr)
        for item in result["failed"][:10]:
            print(f"  - {item['id']}: {item['error']}", file=sys.stderr)
        return 1
    command = "codex-sessions vacuum --all-homes -e" if "shared_deleted" in result else "codex-sessions vacuum -e"
    print(f"提示：如需回收 SQLite 空间，退出相关 Codex 后运行 {command}。")
    return 0


def cmd_prune_atomic(args: argparse.Namespace) -> int:
    category, desc = ATOMIC_COMMANDS[args.command]
    return _run_prune(args, args.command, (category,), desc)


def cmd_prune_default(args: argparse.Namespace) -> int:
    cats = ("review", "sidechat", "archived") if args.no_ghosts else DEFAULT_PRUNE_CATEGORIES
    desc = (
        "Guardian Review + Side Chat + Archived"
        if args.no_ghosts
        else "Guardian Review + Side Chat + Archived + 缺文件幽灵会话"
    )
    return _run_prune(args, "prune", cats, desc)
