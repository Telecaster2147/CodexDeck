"""Read-only evidence for metadata-only user threads."""

from __future__ import annotations

import json
import re
import time
from collections import defaultdict
from contextlib import closing
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from uuid import UUID


def _rows(conn, table, column, ids):
    placeholders = ",".join("?" for _ in ids)
    return conn.execute(f"SELECT DISTINCT {column} FROM {table} WHERE {column} IN ({placeholders})", ids)


def _evidence(home, ids):
    from . import sessions

    for kind in ("state", "thread_history", "goals"):
        for db in home.glob(f"{kind}_*.sqlite"):
            if not re.fullmatch(rf"{kind}_[0-9]+\.sqlite", db.name):
                continue
            with closing(sessions.open_sqlite_ro(db)) as conn:
                tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
                for table in ("thread_items", "thread_turns", "thread_realtime_items", "thread_goals",
                              "thread_goal_continuation_deferrals", "thread_attachments",
                              "guardian_review_feedback", "thread_read_receipts"):
                    if table in tables:
                        yield from (r[0] for r in _rows(conn, table, "thread_id", ids))
                if "thread_spawn_edges" in tables:
                    for column in ("parent_thread_id", "child_thread_id"):
                        yield from (r[0] for r in _rows(conn, "thread_spawn_edges", column, ids))
                if "thread_history_projection_state" in tables:
                    marks = ",".join("?" for _ in ids)
                    for tid, ordinal in conn.execute(
                        f"SELECT thread_id, next_rollout_ordinal FROM thread_history_projection_state "
                        f"WHERE thread_id IN ({marks})", ids,
                    ):
                        if ordinal not in (0, 1):
                            yield tid
                if "threads" in tables:
                    columns = {row[1] for row in conn.execute("PRAGMA table_info(threads)")}
                    for key in ("attached_thread_parent_id", "forked_from_id"):
                        if key in columns:
                            yield from (r[0] for r in _rows(conn, "threads", key, ids))
                    fields = [key for key in (
                        "has_user_event", "first_user_message", "preview", "is_pinned", "name",
                        "title", "tokens_used", "agent_nickname", "agent_role", "agent_path",
                        "attached_thread_parent_id", "forked_from_id", "thread_section_id", "archived",
                    ) if key in columns]
                    marks = ",".join("?" for _ in ids)
                    for row in conn.execute(
                        f"SELECT {','.join(['id', *fields])} FROM threads WHERE id IN ({marks})", ids,
                    ):
                        if any(row[1:]):
                            yield row[0]


def local_evidence(home, candidates):
    """Look for history even when this Home does not have a corresponding threads row."""
    ids = sorted(candidates)
    blocked = set()
    for start in range(0, len(ids), 400):
        blocked.update(_evidence(home, ids[start:start + 400]))
    index = home / "session_index.jsonl"
    if index.is_file():
        with index.open("rb") as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                except ValueError:
                    blocked.update(t for t in ids if t.encode() in line)
                    continue
                if isinstance(row, dict) and row.get("thread_name") and isinstance(row.get("id"), str):
                    blocked.add(row["id"])
    markers = home / "sessions/.codex-auto-goal-clears"
    blocked.update(tid for tid in ids if (markers / tid).exists())
    return blocked


MIN_AGE = 24 * 60 * 60


def _metadata(path: Path, tid: str, references: set):
    """Check just the header and EOF. Collect even unindexed dependencies."""
    with path.open("rb") as stream:
        first = stream.readline()
        more = stream.read(1)
    try:
        row = json.loads(first)
    except ValueError:
        return None
    if not isinstance(row, dict) or row.get("type") != "session_meta":
        return None
    payload = row.get("payload")
    if not isinstance(payload, dict):
        return None
    source = payload.get("source")
    agent = source.get("subagent") if isinstance(source, dict) else None
    spawn = agent.get("thread_spawn") if isinstance(agent, dict) else None
    refs = [payload.get(k) for k in ("forked_from_id", "parent_thread_id", "attached_thread_parent_id")]
    if isinstance(spawn, dict):
        refs.append(spawn.get("parent_thread_id"))
    references.update(value for value in refs if isinstance(value, str))
    try:
        canonical = str(UUID(tid))
    except ValueError:
        return None
    if (more or any(refs) or payload.get("id") != tid or tid != canonical
            or not path.name.endswith(f"-{tid}.jsonl")
            or payload.get("thread_source") != "user" or source not in ("cli", "vscode")
            or any(payload.get(k) for k in (
                "name", "title", "agent_nickname", "first_user_message", "is_pinned",
                "goal", "messages", "has_user_event", "tokens_used", "preview",
            ))):
        return None
    stamp = payload.get("timestamp") or row.get("timestamp")
    try:
        moment = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        return moment.timestamp() if moment.tzinfo else 0
    except (AttributeError, ValueError, OSError, OverflowError):
        return 0


def _classify_root(peers, catalogs, libraries, now):
    references = set()
    seen = set()
    paths = {}
    latest = {}
    blocked = set()
    from .sessions import library_key

    # Homes with both roots shared have the same catalog. Avoid resolving each
    # file through every Home symlink when only the database evidence varies.
    unique = {library_key(home): catalogs[home] for home in peers}
    for catalog in unique.values():
        for tid, files in catalog.items():
            if len(files) != 1:
                blocked.add(tid)
            for path, archived in files:
                path = path.resolve()
                if path in seen:
                    continue
                seen.add(path)
                stamp = _metadata(path, tid, references)
                if archived or tid in paths or stamp is None or path.stat().st_nlink != 1:
                    blocked.add(tid)
                else:
                    paths[tid] = path
                    latest[tid] = max(stamp, path.stat().st_mtime) if stamp else float("inf")
    candidates = paths.keys() - blocked - references
    for home in peers:
        if not candidates:
            return {}
        if home in libraries:
            for row in libraries[home][1]:
                if row.id not in candidates:
                    continue
                if row.category != "main" or row.thread_source != "user":
                    candidates.discard(row.id)
                else:
                    latest[row.id] = max(latest[row.id], row.created_at, row.updated_at)
        candidates.difference_update(local_evidence(home, candidates))
    for home in peers:
        if home not in libraries:
            continue
        rows = libraries[home][1]
        for i, row in enumerate(rows):
            if row.id in candidates:
                rows[i] = replace(row, category="empty", protected=now - latest[row.id] < MIN_AGE)
    return {paths[tid]: tid for tid in candidates}


def classify(homes, catalogs, libraries):
    """Project the empty category only in listing and dedicated cleanup contexts."""
    groups = defaultdict(list)
    for home in homes:
        groups[(home / "sessions").resolve()].append(home)
    now = time.time()
    paths = {}
    for peers in groups.values():
        paths.update(_classify_root(peers, catalogs, libraries, now))
    return paths


def plan(args):
    from . import sessions

    homes = sessions.related_homes(args.codex_home)
    args.affected_homes = [str(h) for h in homes]
    args.skipped_shared = {}
    for home in homes:
        sessions.check_local_databases(home)
    catalogs = sessions.session_catalogs(homes)
    libraries, _ = sessions.classified_libraries(homes, catalogs)
    if args.codex_home not in libraries:
        raise FileNotFoundError(f"未找到本地会话索引：{args.codex_home}")
    db, records, _, _ = libraries[args.codex_home]
    targets = {}
    requested = set(args.empty_ids or [])
    for home, (_, rows, _, _) in libraries.items():
        if not args.prune_all and home != args.codex_home:
            continue
        for row in rows:
            if row.category != "empty" or (requested and row.id not in requested):
                continue
            if row.protected:
                args.skipped_shared[row.id] = "不足 24 小时或无法核实创建时间"
            else:
                targets.setdefault(row.id, row)

    from .sessions_delete_guard import verified_paths

    _, conflicts, _ = verified_paths(homes, catalogs, targets.values())
    args.skipped_shared.update(conflicts)
    for tid in targets.keys() & args.skipped_shared.keys():
        del targets[tid]
    if not args.json:
        print("受影响 Home：" + "、".join(args.affected_homes))
        for tid, reason in args.skipped_shared.items():
            print(f"  保护 {tid[:12]} · {reason}")
    if args.execute and hasattr(args, "approved_empty"):
        approved = args.approved_empty.get(str(args.codex_home))
        if approved != json.loads(json.dumps([row.to_dict() for row in targets.values()])):
            raise RuntimeError("空会话清理范围已变化，请重新预览。")
    return db, records, list(targets.values())


def execute(args, targets):
    from . import sessions

    homes = args.affected_homes.copy()

    def validate():
        _, _, fresh = plan(args)
        if targets != fresh or homes != args.affected_homes:
            raise RuntimeError("空会话或关联 Home 已变化，请重新预览。")

    return sessions.execute_shared_deletions(args.codex_home, targets, before_commit=validate)
