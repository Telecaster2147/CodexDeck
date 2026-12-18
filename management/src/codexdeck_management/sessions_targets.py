"""Target resolution and cross-Home deletion checks."""

from __future__ import annotations

import argparse
import re
from collections import Counter

from .sessions_catalog import library_key, read_libraries, session_catalogs
from .sessions_delete_guard import verified_paths
from .sessions_scope import related_homes
from .sessions_store import ThreadRecord, _truncate, fmt_ts


class AmbiguousTargetError(ValueError):
    def __init__(self, query: str, matches: list[ThreadRecord]):
        self.query = query
        self.matches = matches
        lines = [f"目标 '{query}' 匹配到多个会话，请改用更精确的线程 ID 前缀："]
        for rec in matches:
            lines.append(
                f"  - {rec.id}  [{rec.category}]  name={rec.name or '-'}  "
                f"cwd={rec.cwd or '-'}  updated={fmt_ts(rec.updated_at)}  "
                f"title={_truncate(rec.title, 40)}"
            )
        super().__init__("\n".join(lines))


def resolve_session_target(
    query: str,
    records: list[ThreadRecord],
    *,
    prefer_active_main: bool = False,
) -> tuple[ThreadRecord, list[ThreadRecord]]:
    """Resolve a user-provided name, title substring, or UUID/prefix to a single ThreadRecord.

    Returns (matched_record, shadowed_others) where shadowed_others are non-preferred matches
    skipped because prefer_active_main prioritized an active main session.
    """
    q = query.strip()
    if not q:
        raise ValueError("目标名称或线程 ID 不能为空。")
    q_low = q.casefold()

    # 1. Exact UUID match across all records
    exact_id = [r for r in records if r.id.casefold() == q_low]
    if len(exact_id) == 1:
        return exact_id[0], []

    def _match_pool(pool: list[ThreadRecord]) -> list[ThreadRecord]:
        # Priority A: UUID prefix (>= 6 hex/hyphen chars)
        if len(q) >= 6 and re.fullmatch(r"[0-9a-f-]+", q_low):
            pref = [r for r in pool if r.id.casefold().startswith(q_low)]
            if pref:
                return pref
        # Priority B: Exact session name (case-insensitive)
        exact_name = [r for r in pool if r.name and r.name.casefold() == q_low]
        if exact_name:
            return exact_name
        # Priority C: Exact agent_nickname
        exact_nick = [r for r in pool if r.agent_nickname and r.agent_nickname.casefold() == q_low]
        if exact_nick:
            return exact_nick
        # Priority D: Substring in name
        sub_name = [r for r in pool if r.name and q_low in r.name.casefold()]
        if sub_name:
            return sub_name
        # Priority E: Substring in title
        sub_title = [r for r in pool if r.title and q_low in r.title.casefold()]
        if sub_title:
            return sub_title
        return []

    if prefer_active_main:
        active_mains = [r for r in records if r.category == "main"]
        main_hits = _match_pool(active_mains)
        if len(main_hits) == 1:
            all_hits = _match_pool(records)
            shadowed = [r for r in all_hits if r.id != main_hits[0].id]
            return main_hits[0], shadowed
        if len(main_hits) > 1:
            raise AmbiguousTargetError(query, main_hits)
        # Fallback to other active sessions (e.g. a subagent that spawned nested subagents)
        other_active = [r for r in records if r.archived == 0 and r.category != "main"]
        other_hits = _match_pool(other_active)
        if len(other_hits) == 1:
            return other_hits[0], []
        if len(other_hits) > 1:
            raise AmbiguousTargetError(query, other_hits)

    all_hits = _match_pool(records)
    if len(all_hits) == 1:
        return all_hits[0], []
    if len(all_hits) > 1:
        raise AmbiguousTargetError(query, all_hits)
    raise LookupError(f"未找到匹配的会话：'{query}'（可先运行 codex-sessions list --all 查看名称与 ID）。")


def filter_shared_targets(args: argparse.Namespace, targets: list[ThreadRecord], *,
                          scope=None) -> list[ThreadRecord]:
    home = args.codex_home
    homes = related_homes(home) if scope is None else scope[0]
    args.affected_homes = [str(item) for item in homes]
    args.skipped_shared = {}
    args.review_owners = {}
    if not targets:
        return targets
    files = session_catalogs(homes) if scope is None else scope[1]
    libraries = read_libraries(homes, files) if scope is None else scope[2]
    by_id: dict[str, list[ThreadRecord]] = {}
    edges: dict[str, set[str]] = {}
    for _, records, _, parents in libraries.values():
        for child, ids in parents.items():
            edges.setdefault(child, set()).update(ids)
        for rec in records:
            by_id.setdefault(rec.id, []).append(rec)
            if rec.attached_thread_parent_id:
                edges.setdefault(rec.id, set()).add(rec.attached_thread_parent_id)
    # A fork can depend on a file before its local index has caught up.
    unique = {library_key(h): files[h] for h in homes}
    catalog = {entries.physical[path]: (tid, entries.headers[path])
               for entries in unique.values() for tid, paths in entries.items() for path, _ in paths}
    forks: dict[str, set[str]] = {}
    reviews = {}
    for tid, header in catalog.values():
        if header.fork:
            forks.setdefault(tid, set()).add(header.fork)
        if header.guardian_parent is not None and header.thread_id == tid:
            reviews[tid] = header.guardian_parent
        if header.parents:
            edges.setdefault(tid, set()).update(header.parents)
    protected_parents = {
        tid for tid, rows in by_id.items() if any(row.category in {"main", "other"} for row in rows)
    }
    while children := {child for child, parents in edges.items()
                       if child not in protected_parents and parents & protected_parents}:
        protected_parents.update(children)
    explicit = args.command == "delete"
    subagents = args.command == "prune-subagents" or (explicit and args.with_subagents)
    # Guardian reviews are disposable audit records, not spawned workers.
    reviews = {
        tid: owner for tid, owner in reviews.items()
        if owner and edges.get(tid) == {owner} and by_id.get(tid)
        and all(row.category == "review" and row.thread_source == "guardian_review"
                for row in by_id[tid])
    }
    selected = {rec.id for rec in targets}
    attached = {}
    if args.command == "prune-subagents":
        agents = {rec.id for rec in targets if rec.category == "subagent"}
        attached = {tid: owner for tid, owner in reviews.items() if owner in agents}
        targets = [*targets, *(by_id[tid][0] for tid in sorted(attached.keys() - selected))]
        selected.update(attached)
    args.review_owners = attached
    _, conflicts, _ = verified_paths(homes, files, targets)
    skipped = args.skipped_shared
    for rec in targets:
        tid = rec.id
        paths = {path.resolve() for index in files.values() for path, _ in index.get(tid, [])}
        rows = by_id.get(tid, [])
        if tid in conflicts:
            skipped[tid] = conflicts[tid]
        elif paths and len({row.archived for row in rows} | {
            int(archived) for index in files.values() for _, archived in index.get(tid, [])
        }) > 1:
            skipped[tid] = "归档索引不一致，请先 align"
        elif any(row.protected and not (
            explicit and args.allow_main and row.category == "main"
            or subagents and row.category == "subagent"
        ) for row in rows):
            skipped[tid] = "有 Home 仍将它标为受保护会话"
        elif paths and not subagents and tid not in reviews and tid in protected_parents and any(
            row.thread_source == "subagent" or row.category == "subagent"
            or row.source.startswith('{"subagent"') for row in rows
        ):
            skipped[tid] = "仍有受保护的父会话"
        elif subagents and rec.category == "subagent" and len(edges.get(tid, set())) > 1:
            skipped[tid] = "子代理仍有其他父会话"
    # Re-evaluate dependencies after a candidate is skipped.
    while True:
        deleting = selected - skipped.keys()
        fork_parents = {parent for child, parents in forks.items() if child not in deleting
                        for parent in parents}
        spawn_parents = {parent for child, parents in edges.items() if child not in deleting
                         for parent in parents}
        blocked = deleting & (fork_parents | spawn_parents)
        detached = {tid for tid, owner in attached.items() if tid in deleting and owner not in deleting}
        if detached:
            for tid in detached:
                skipped[tid] = "所属子代理已跳过，保留附属审查"
            continue
        if not blocked:
            break
        for tid in blocked:
            skipped[tid] = ("仍有保留的 fork 会话依赖它" if tid in fork_parents
                            else "仍有未获批准或受保护的子会话，无法安全级联删除")
    if not args.json:
        print("受影响 Home：" + "、".join(args.affected_homes))
        for reason, count in Counter(skipped.values()).items():
            sample = next(tid for tid in skipped if skipped[tid] == reason)
            print(f"  跳过 {count} 条 · {reason}（示例 {sample[:12]}）")
        if skipped:
            print("  逐条原因见 --json 的 skipped_shared")
    return [rec for rec in targets if rec.id not in skipped]


def recheck_deletion(args, targets):
    probe = argparse.Namespace(**{**vars(args), "json": True})
    if (filter_shared_targets(probe, targets) != targets or probe.affected_homes != args.affected_homes
            or any(probe.review_owners.get(row.id) != args.review_owners.get(row.id) for row in targets)):
        raise RuntimeError("会话依赖或关联 Home 已变化，请重新预览。")
