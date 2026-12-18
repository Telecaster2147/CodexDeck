"""Physical rollout catalogs, classification and thread relationships."""

from __future__ import annotations

import json
import os
import re
import stat as stat_mode
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from .sessions_rollouts import RolloutHeader, read_rollout_header, rollout_version
from .sessions_scope import SHARED_SESSION_DIRS
from .sessions_store import open_sqlite_ro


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
