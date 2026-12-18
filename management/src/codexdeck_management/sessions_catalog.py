"""Physical rollout catalogs, classification and thread relationships."""

from __future__ import annotations

import json
import os
import re
import stat as stat_mode
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from .sessions_rollouts import RolloutHeader, read_rollout_header, rollout_version
from .sessions_scope import SHARED_SESSION_DIRS
from .sessions_store import ThreadRecord, find_state_db, local_state_db, open_sqlite_ro


def _rollout_metadata(rollout_path: Path | None) -> dict[str, Any]:
    """Read the session metadata header without decoding the rest of the rollout."""
    if rollout_path is None:
        return {}
    try:
        with rollout_path.open("rb") as fh:
            obj = json.loads(fh.readline())
        if isinstance(obj, dict) and isinstance(obj.get("payload"), dict):
            return obj["payload"]
    except (OSError, ValueError):
        pass
    return {}


def _read_forked_from_id(rollout_path: Path | None) -> str | None:
    fid = _rollout_metadata(rollout_path).get("forked_from_id")
    return fid if isinstance(fid, str) and fid else None


def rollout_id(path: Path) -> str | None:
    header = read_rollout_header(path)
    return header.thread_id if header.session_meta else None


class SessionCatalog(dict):
    """Home-local rollout paths and evidence collected during this directory scan."""

    def __init__(self):
        super().__init__()
        self.headers: dict[Path, RolloutHeader] = {}
        self.physical: dict[Path, Path] = {}


def session_files(home: Path, *, reuse=None) -> SessionCatalog:
    """Map rollout IDs to files under this Home's active and archived roots."""
    result = SessionCatalog()
    cache = {} if reuse is None else reuse

    def fail(error: OSError) -> None:
        raise error

    for name in ("sessions", "archived_sessions"):
        root = home / name
        if not root.exists() and not root.is_symlink():
            continue
        if not root.is_dir():
            raise ValueError(f"会话根目录失效：{root}")
        physical_root = root.resolve()
        for folder, _, files in os.walk(root, onerror=fail):
            for filename in files:
                if not filename.startswith("rollout-") or not filename.endswith(".jsonl"):
                    continue
                path = Path(folder) / filename
                info = path.lstat()
                if not stat_mode.S_ISREG(info.st_mode):
                    raise ValueError(f"无法安全识别会话文件：{path}")
                key = rollout_version(info)
                header = cache.get(key)
                if header is None:
                    header = read_rollout_header(path)
                    cache[rollout_version(header.info)] = header
                tid = header.thread_id if header.session_meta else None
                if tid is None:
                    match = re.search(r"([0-9a-f-]{36})\.jsonl$", path.name)
                    if match is not None:
                        tid = match[1]
                if tid is not None:
                    result.setdefault(tid, []).append((path, name == "archived_sessions"))
                    result.headers[path] = header
                    result.physical[path] = physical_root / path.relative_to(root)
    return result


def home_map(homes, operation):
    """Bound independent work, join before the next phase, preserve Home order."""
    homes = list(dict.fromkeys(homes))
    if len(homes) < 2:
        return {home: operation(home) for home in homes}
    with ThreadPoolExecutor(max_workers=3, thread_name_prefix="sessions") as pool:
        return dict(zip(homes, pool.map(operation, homes)))


def session_catalogs(homes, *, seed=None):
    """Scan each ordered root pair once per phase. Keep Home-local path spellings."""
    roots = {}
    result = {}
    cache = {}
    for home in homes:
        key = library_key(home)
        if key not in roots:
            roots[key] = home
            if seed is not None and home in seed:
                result[home] = seed[home]
            else:
                result[home] = session_files(home, reuse=cache) if cache else session_files(home)
            cache.update((rollout_version(header.info), header) for header in result[home].headers.values())
        else:
            source = roots[key]
            catalog = SessionCatalog()
            original = result[source]
            for tid, paths in original.items():
                for path, archived in paths:
                    local = home / path.relative_to(source)
                    catalog.setdefault(tid, []).append((local, archived))
                    catalog.headers[local] = original.headers[path]
                    catalog.physical[local] = original.physical[path]
            result[home] = catalog
    return result


def library_key(home):
    return tuple((home / name).resolve() for name in SHARED_SESSION_DIRS)


def read_libraries(homes, catalogs):
    # Each Home retains its own SQLite classification and original path spelling.
    return {home: load_sessions(home, catalog=catalogs[home])
            for home in homes if local_state_db(home) is not None}


def indexed_rollout(raw: str, candidates: list[tuple[Path, bool]]) -> tuple[Path | None, bool | None]:
    if len(candidates) == 1:
        return candidates[0]
    if candidates and raw:
        path = Path(raw).resolve()
        for candidate, archived in candidates:
            if candidate.resolve() == path:
                return candidate, archived
    return None, None


def _thread_rows(state_db: Path):
    conn = open_sqlite_ro(state_db)
    try:
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(threads)")}
        wanted = [
            "id",
            "rollout_path",
            "created_at",
            "updated_at",
            "source",
            "cwd",
            "title",
            "tokens_used",
            "archived",
            "archived_at",
            "agent_nickname",
            "agent_role",
            "thread_source",
            "name",
            "is_pinned",
            "attached_thread_parent_id",
        ]
        select_exprs = [c if c in cols else f"NULL AS {c}" for c in wanted]
        raw_rows = conn.execute(
            f"SELECT {', '.join(select_exprs)} FROM threads ORDER BY updated_at DESC"
        ).fetchall()

        children_map: dict[str, list[str]] = {}
        parents_map: dict[str, list[str]] = {}
        has_edges = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='thread_spawn_edges'"
        ).fetchone() is not None
        if has_edges:
            for edge in conn.execute(
                "SELECT parent_thread_id, child_thread_id FROM thread_spawn_edges"
            ):
                p_id = edge["parent_thread_id"]
                c_id = edge["child_thread_id"]
                children_map.setdefault(p_id, []).append(c_id)
                parents_map.setdefault(c_id, []).append(p_id)
    finally:
        conn.close()
    return raw_rows, children_map, parents_map


def load_sessions(codex_home: Path, *, catalog=None) -> tuple[Path, list[ThreadRecord], dict[str, list[str]], dict[str, list[str]]]:
    """Load and classify all threads from state_*.sqlite.

    Returns (state_db_path, threads, children_map, parents_map).
    """
    state_db = find_state_db(codex_home)
    raw_rows, children_map, parents_map = _thread_rows(state_db)

    files = session_files(codex_home) if catalog is None else catalog
    # First pass: determine raw category & rollout file presence
    provisional: dict[str, dict[str, Any]] = {}
    main_ids: set[str] = set()
    for row in raw_rows:
        tid = row["id"]
        rpath_str = row["rollout_path"] or ""
        rpath, on_disk_archived = indexed_rollout(rpath_str, files.get(tid, []))
        exists = rpath is not None
        if exists and isinstance(files, SessionCatalog):
            header = files.headers[rpath]
            size = header.info.st_size
            forked_from_id = header.fork
        else:
            size = rpath.stat().st_size if rpath is not None else 0
            forked_from_id = _read_forked_from_id(rpath) if exists else None
        archived = int(row["archived"] or 0)
        tsrc = row["thread_source"] or ""
        src_val = row["source"] or ""
        attached_parent = row["attached_thread_parent_id"] or None

        # Infer effective thread_source when DB column is NULL/empty (e.g. backfilled rollouts)
        if not tsrc:
            if "guardian_review" in src_val:
                tsrc = "guardian_review"
            elif src_val.startswith('{"subagent"'):
                tsrc = "subagent"
            elif attached_parent:
                tsrc = "tui_side_chat"
            else:
                tsrc = "user"

        if not exists and tid not in files:
            cat = "ghost"
        elif on_disk_archived is True or (on_disk_archived is None and archived == 1):
            cat = "archived"
        elif tsrc == "guardian_review":
            cat = "review"
        elif tsrc == "tui_side_chat" or (attached_parent and tsrc != "user"):
            cat = "sidechat"
        elif not exists:
            cat = "ghost"
        elif tsrc == "user":
            cat = "main"
            main_ids.add(tid)
        elif tsrc == "subagent":
            cat = "subagent"
        else:
            cat = "other"

        provisional[tid] = {
            "row": row,
            "path": str(rpath) if rpath else rpath_str,
            "exists": exists,
            "size": size,
            "category": cat,
            "attached_parent": attached_parent,
            "forked_from_id": forked_from_id,
        }

    # BFS from each active main session over thread_spawn_edges to mark protected active subagents
    root_main_for: dict[str, str] = {}
    protected_subagent_ids: set[str] = set()
    for mid in main_ids:
        queue = deque(children_map.get(mid, ()))
        visited: set[str] = {mid}
        while queue:
            cid = queue.popleft()
            if cid in visited:
                continue
            visited.add(cid)
            info = provisional.get(cid)
            if info is not None and info["category"] == "subagent":
                protected_subagent_ids.add(cid)
                root_main_for.setdefault(cid, mid)
            for nxt in children_map.get(cid, ()):
                if nxt not in visited:
                    queue.append(nxt)

    # Walk UPWARD along forked_from_id from every protected active session to find fork ancestors
    fork_protected_by: dict[str, set[str]] = {}
    seed_ids = list(main_ids) + [
        tid for tid, info in provisional.items() if info["category"] == "other"
    ] + list(protected_subagent_ids)
    for seed in seed_ids:
        seed_info = provisional[seed]
        # Attribute dependency to the active main session name (or root_main if subagent)
        owner_id = root_main_for.get(seed, seed)
        owner_row = provisional[owner_id]["row"]
        owner_label = owner_row["name"] or owner_id[:12]

        cur = seed_info["forked_from_id"]
        seen_chain: set[str] = {seed}
        while cur and cur not in seen_chain:
            seen_chain.add(cur)
            if cur in provisional:
                anc_cat = provisional[cur]["category"]
                if anc_cat not in {"main", "subagent", "other"}:
                    fork_protected_by.setdefault(cur, set()).add(owner_label)
                cur = provisional[cur]["forked_from_id"]
            else:
                break

    records: list[ThreadRecord] = []
    for row in raw_rows:
        tid = row["id"]
        info = provisional[tid]
        cat = info["category"]
        dep_owners = tuple(sorted(fork_protected_by.get(tid, ())))
        if dep_owners and cat not in {"main", "subagent", "other"}:
            cat = "fork_ancestor"
        protected = cat in {"main", "other", "fork_ancestor"} or tid in protected_subagent_ids
        records.append(
            ThreadRecord(
                id=tid,
                rollout_path=info["path"],
                created_at=int(row["created_at"] or 0),
                updated_at=int(row["updated_at"] or 0),
                source=row["source"] or "",
                cwd=row["cwd"] or "",
                title=row["title"] or "",
                tokens_used=int(row["tokens_used"] or 0),
                archived=int(row["archived"] or 0),
                archived_at=row["archived_at"],
                agent_nickname=row["agent_nickname"],
                agent_role=row["agent_role"],
                thread_source=row["thread_source"],
                name=row["name"],
                is_pinned=int(row["is_pinned"] or 0),
                attached_thread_parent_id=info["attached_parent"],
                rollout_exists=info["exists"],
                rollout_size=info["size"],
                category=cat,
                parent_ids=tuple(parents_map.get(tid, ())),
                root_main_id=root_main_for.get(tid),
                forked_from_id=info["forked_from_id"],
                fork_protected_by=dep_owners,
                protected=protected,
            )
        )
    return state_db, records, children_map, parents_map


def collect_descendant_subagents(
    root_id: str,
    records_by_id: dict[str, ThreadRecord],
    children_map: dict[str, list[str]],
    *,
    include_sidechats: bool = False,
) -> list[tuple[int, ThreadRecord]]:
    """Return list of (depth, ThreadRecord) for active descendant subagents of root_id."""
    results: list[tuple[int, ThreadRecord]] = []
    visited: set[str] = {root_id}
    queue: deque[tuple[str, int]] = deque()
    for cid in children_map.get(root_id, ()):
        queue.append((cid, 1))

    # Optionally include sidechats attached to root_id or any of its descendants
    attached_by_parent: dict[str, list[str]] = {}
    if include_sidechats:
        for rec in records_by_id.values():
            if rec.attached_thread_parent_id and rec.archived == 0:
                attached_by_parent.setdefault(rec.attached_thread_parent_id, []).append(rec.id)
        for sid in attached_by_parent.get(root_id, ()):
            queue.append((sid, 1))

    while queue:
        cid, depth = queue.popleft()
        if cid in visited:
            continue
        visited.add(cid)
        rec = records_by_id.get(cid)
        if rec is None:
            continue
        if rec.archived == 0 and (
            rec.category == "subagent"
            or (rec.category == "ghost" and rec.thread_source == "subagent")
            or (include_sidechats and rec.category == "sidechat")
        ):
            results.append((depth, rec))
        for nxt in children_map.get(cid, ()):
            if nxt not in visited:
                queue.append((nxt, depth + 1))
        if include_sidechats:
            for sid in attached_by_parent.get(cid, ()):
                if sid not in visited:
                    queue.append((sid, depth + 1))

    results.sort(key=lambda item: (item[0], -item[1].updated_at, item[1].id))
    return results


def classified_libraries(homes, catalogs):
    from .sessions_empty import classify

    libraries = read_libraries(homes, catalogs)
    empty_paths = classify(homes, catalogs, libraries)
    return libraries, empty_paths
