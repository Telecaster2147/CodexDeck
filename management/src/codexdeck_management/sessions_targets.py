"""Target resolution and cross-Home deletion checks."""

from __future__ import annotations

import re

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
