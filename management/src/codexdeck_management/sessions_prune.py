"""Scoped prune plans and explicit deletion commands."""

from __future__ import annotations

import argparse
import io
import json
from contextlib import redirect_stdout

from .sessions_catalog import load_sessions, read_libraries, session_catalogs, session_files
from .sessions_delete_guard import check_approval
from .sessions_scope import prune_scopes, related_homes, require_idle_homes
from .sessions_store import ATOMIC_COMMANDS, DEFAULT_PRUNE_CATEGORIES
from .sessions_targets import filter_shared_targets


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
