#!/usr/bin/env python3
"""Codex 多 Home 会话管理工具（默认只预览，-e/--execute 执行）。

特性：
- 严格区分原子清理子命令：prune-reviews / prune-sidechats / prune-archived / prune-ghosts
- 默认合并清理 prune：一次性清理 guardian_review + sidechat + archived + 缺文件幽灵会话，
  并硬保护所有在用主会话及其活跃 subagents
- align (fix-visibility)：对齐 state_*.sqlite 的 model_provider、无损清除 rollout 第 1 行及数据库中的
  旧账号绑定（creator_account_id / creator_user_id，保持精确字节偏移不变），并清理 session_index.jsonl 异常行
- prune-subagents <名称/ID>：支持通过会话名称、标题或线程 ID 前缀解析主会话，清理其子代理和附属 Guardian Review
- vacuum：SQLite 空间回收（所有删除均直接彻底删除，不留备份）
"""
from __future__ import annotations

import argparse
import copy
import fcntl
import filecmp
import io
import json
import os
import re
import select
import shutil
import sqlite3
import stat as stat_mode
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import uuid
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager, nullcontext, redirect_stdout
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from codexdeck.xdg import cache_home, private_directory, state_home

from codexdeck_management import thread_names

from . import sessions_delete_journal, sessions_delete_recovery
from .sessions_delete_guard import check_approval, raw_pointers, verified_paths
from .sessions_guards import MaintenanceBusy, identity
from .sessions_rollouts import RolloutHeader, read_rollout_header, rollout_version

VERSION = "1.1.0"

CATEGORY_ORDER = (
    "main",
    "subagent",
    "fork_ancestor",
    "sidechat",
    "review",
    "archived",
    "ghost",
    "empty",
    "other",
)

CATEGORY_LABELS = {
    "main": "在用主会话 (protected)",
    "subagent": "活跃 Subagent",
    "fork_ancestor": "受 Fork 链保护 (protected)",
    "sidechat": "Side Chat",
    "review": "Guardian Review",
    "archived": "已归档会话 (Archived)",
    "ghost": "缺文件幽灵会话 (Ghost)",
    "empty": "空会话",
    "other": "其他未分类 (protected)",
}

DEFAULT_PRUNE_CATEGORIES = ("review", "sidechat", "archived", "ghost")
ATOMIC_COMMANDS = {
    "prune-reviews": ("review", "Guardian Review 会话"),
    "prune-sidechats": ("sidechat", "Side Chat 会话"),
    "prune-archived": ("archived", "已归档会话"),
    "prune-ghosts": ("ghost", "缺文件幽灵会话"),
    "prune-empty": ("empty", "满 24 小时且无历史或依赖的空会话"),
}


@dataclass(frozen=True)
class ThreadRecord:
    id: str
    rollout_path: str
    created_at: int
    updated_at: int
    source: str
    cwd: str
    title: str
    tokens_used: int
    archived: int
    archived_at: int | None
    agent_nickname: str | None
    agent_role: str | None
    thread_source: str | None
    name: str | None
    is_pinned: int
    attached_thread_parent_id: str | None
    rollout_exists: bool
    rollout_size: int
    category: str
    parent_ids: tuple[str, ...]
    root_main_id: str | None
    forked_from_id: str | None
    fork_protected_by: tuple[str, ...]
    protected: bool

    def display_name(self) -> str:
        if self.name:
            return self.name
        if self.agent_nickname:
            role = f"/{self.agent_role}" if self.agent_role else ""
            return f"{self.agent_nickname}{role}"
        if self.title:
            return _truncate(self.title.replace("\n", " "), 40)
        return self.id[:12]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _truncate(text: str, limit: int) -> str:
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 1)] + "…"


def fmt_size(num_bytes: int) -> str:
    value = float(max(0, num_bytes))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024.0 or unit == "TB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.2f} {unit}"
        value /= 1024.0
    return f"{num_bytes} B"


def fmt_ts(ts: int | None) -> str:
    if not ts:
        return "-"
    # Handle milliseconds vs seconds
    sec = ts / 1000.0 if ts > 10_000_000_000 else float(ts)
    try:
        return datetime.fromtimestamp(sec).strftime("%Y-%m-%d %H:%M")
    except (OSError, OverflowError, ValueError):
        return str(ts)


def find_state_db(codex_home: Path) -> Path:
    candidates: list[tuple[int, Path]] = []
    if codex_home.is_dir():
        for entry in codex_home.iterdir():
            m = re.fullmatch(r"state_(\d+)\.sqlite", entry.name)
            if m and entry.is_file():
                candidates.append((int(m.group(1)), entry))
    if not candidates:
        raise FileNotFoundError(f"在 {codex_home} 中未找到 state_*.sqlite")
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def find_history_dbs(codex_home: Path) -> list[Path]:
    result: list[tuple[int, Path]] = []
    if codex_home.is_dir():
        for entry in codex_home.iterdir():
            m = re.fullmatch(r"thread_history_(\d+)\.sqlite", entry.name)
            if m and entry.is_file():
                result.append((int(m.group(1)), entry))
    result.sort(key=lambda item: item[0], reverse=True)
    return [p for _, p in result]


def resolve_codex_bin(explicit: Path | None, codex_home: Path) -> Path | None:
    candidates: list[Path] = []
    if explicit is not None:
        candidates.append(explicit.expanduser())
    env_bin = os.environ.get("CODEX_APP_SERVER_EXECUTABLE")
    if env_bin:
        candidates.append(Path(env_bin).expanduser())
    candidates.append(codex_home / "packages" / "app-server-daemon" / "current" / "bin" / "codex")
    candidates.append(Path.home() / ".codex" / "packages" / "app-server-daemon" / "current" / "bin" / "codex")
    which = shutil.which("codex")
    if which:
        candidates.append(Path(which))
    for path in candidates:
        if path.is_file() and os.access(path, os.X_OK):
            return path
    return None


def open_sqlite_ro(db_path: Path) -> sqlite3.Connection:
    # WAL-mode files without a WAL may require a writable directory to initialize SHM.
    uri = db_path.absolute().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    try:
        conn.execute("PRAGMA schema_version").fetchone()
    except sqlite3.OperationalError:
        conn.close()
        wal = db_path.with_name(db_path.name + "-wal")
        if wal.exists() and wal.stat().st_size:
            raise
        conn = sqlite3.connect(uri + "&immutable=1", uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    return conn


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


class AppServerClient:
    """Minimal JSON-RPC client for official `codex app-server`.

    Uses raw unbuffered os.read() + explicit bytearray line buffer so select()
    never starves on lines already buffered in Python's TextIOWrapper, and
    drains stderr in a daemon thread so the 64 KB OS pipe buffer never deadlocks.
    """

    def __init__(self, codex_bin: Path, codex_home: Path, timeout: float = 30.0):
        self.codex_bin = codex_bin
        self.codex_home = codex_home
        self.timeout = timeout
        self.proc: subprocess.Popen[bytes] | None = None
        self._next_id = 1
        self._buf = bytearray()
        self._stderr_tail: deque[str] = deque(maxlen=200)
        self._stderr_thread: threading.Thread | None = None
        self.deleted_notifications: set[str] = set()

    def _drain_stderr(self, pipe) -> None:
        try:
            for raw in iter(pipe.readline, b""):
                text = raw.decode("utf-8", errors="replace").rstrip()
                if text:
                    self._stderr_tail.append(text)
        except OSError:
            pass

    def stderr_summary(self) -> str:
        return " | ".join(list(self._stderr_tail)[-5:])[:300]

    def __enter__(self) -> "AppServerClient":
        env = os.environ.copy()
        env["CODEX_HOME"] = str(self.codex_home)
        self._buf.clear()
        self._stderr_tail.clear()
        self.deleted_notifications.clear()
        self.proc = subprocess.Popen(
            [str(self.codex_bin), "app-server"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            env=env,
        )
        self._stderr_thread = threading.Thread(
            target=self._drain_stderr,
            args=(self.proc.stderr,),
            daemon=True,
        )
        self._stderr_thread.start()
        self._rpc(
            "initialize",
            {
                "clientInfo": {"name": "codex-sessions", "version": VERSION},
                "capabilities": {"experimentalApi": True},
            },
            req_id=0,
        )
        self._send({"method": "initialized"})
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self.proc is not None:
            try:
                if self.proc.stdin:
                    self.proc.stdin.close()
            except OSError:
                pass
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
            if self._stderr_thread is not None:
                self._stderr_thread.join(timeout=1.0)
                self._stderr_thread = None
            self.proc = None

    def _send(self, payload: dict[str, Any]) -> None:
        assert self.proc is not None and self.proc.stdin is not None
        data = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        self.proc.stdin.write(data)
        self.proc.stdin.flush()

    def _readline_with_deadline(self, deadline: float, method: str) -> str:
        assert self.proc is not None and self.proc.stdout is not None
        fd = self.proc.stdout.fileno()
        while True:
            nl = self._buf.find(b"\n")
            if nl != -1:
                raw_line = bytes(self._buf[:nl])
                del self._buf[: nl + 1]
                return raw_line.decode("utf-8", errors="replace").strip()

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                tail = self.stderr_summary()
                raise TimeoutError(
                    f"codex app-server RPC '{method}' 超时（>{self.timeout:.0f}s）"
                    + (f"；stderr: {tail}" if tail else "")
                )

            ready, _, _ = select.select([fd], [], [], min(remaining, 0.25))
            if not ready:
                if self.proc.poll() is not None:
                    raise RuntimeError(
                        f"codex app-server 提前退出（code={self.proc.returncode}）：{self.stderr_summary()}"
                    )
                continue

            chunk = os.read(fd, 65536)
            if not chunk:
                raise RuntimeError(
                    f"codex app-server stdout 关闭：{self.stderr_summary()}"
                )
            self._buf.extend(chunk)

    def _record_notification(self, msg: dict[str, Any]) -> None:
        if msg.get("method") == "thread/deleted":
            params = msg.get("params")
            if isinstance(params, dict):
                tid = params.get("threadId")
                if isinstance(tid, str) and tid:
                    self.deleted_notifications.add(tid)

    def drain_notifications(self, wait_seconds: float = 0.0) -> None:
        """Consume any buffered or ready stdout notification lines (e.g. thread/deleted)."""
        if self.proc is None or self.proc.stdout is None:
            return
        fd = self.proc.stdout.fileno()
        first_wait = max(0.0, wait_seconds)
        while True:
            while True:
                nl = self._buf.find(b"\n")
                if nl == -1:
                    break
                raw_line = bytes(self._buf[:nl])
                del self._buf[: nl + 1]
                text = raw_line.decode("utf-8", errors="replace").strip()
                if not text:
                    continue
                try:
                    msg = json.loads(text)
                except json.JSONDecodeError:
                    continue
                if isinstance(msg, dict) and "id" not in msg:
                    self._record_notification(msg)

            ready, _, _ = select.select([fd], [], [], first_wait)
            first_wait = 0.0
            if not ready:
                break
            try:
                chunk = os.read(fd, 65536)
            except OSError:
                break
            if not chunk:
                break
            self._buf.extend(chunk)

    def _rpc(self, method: str, params: dict[str, Any], req_id: int | None = None) -> Any:
        if req_id is None:
            req_id = self._next_id
            self._next_id += 1
        self._send({"id": req_id, "method": method, "params": params})

        deadline = time.monotonic() + self.timeout
        while True:
            line = self._readline_with_deadline(deadline, method)
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(msg, dict):
                continue
            if msg.get("id") == req_id:
                if "error" in msg and msg["error"] is not None:
                    err_obj = msg["error"]
                    raise RuntimeError(
                        f"RPC {method} 失败：{err_obj.get('message', err_obj)}"
                    )
                return msg.get("result")
            self._record_notification(msg)

    def delete_thread(self, thread_id: str) -> Any:
        return self._rpc("thread/delete", {"threadId": thread_id})


class ProgressReporter:
    """Live progress reporter (TTY single-line refresh, non-TTY throttled lines)."""

    def __init__(self, stream, *, enabled: bool = True):
        self.stream = stream
        self.enabled = enabled
        self.is_tty = bool(enabled and hasattr(stream, "isatty") and stream.isatty())
        self._last_len = 0
        self._last_emit = 0.0
        self._in_line = False

    def note(self, msg: str) -> None:
        if not self.enabled:
            return
        self.finish_line()
        self.stream.write(msg + "\n")
        self.stream.flush()

    def update(self, text: str, *, force: bool = False) -> None:
        if not self.enabled:
            return
        now = time.monotonic()
        if not force and (now - self._last_emit) < (0.08 if self.is_tty else 0.8):
            return
        self._last_emit = now
        if self.is_tty:
            pad = max(0, self._last_len - len(text))
            self.stream.write("\r" + text + (" " * pad))
            self.stream.flush()
            self._last_len = len(text)
            self._in_line = True
        else:
            self.stream.write(text + "\n")
            self.stream.flush()

    def finish_line(self) -> None:
        if self._in_line:
            self.stream.write("\n")
            self.stream.flush()
            self._in_line = False
            self._last_len = 0


def _fmt_duration(seconds: float) -> str:
    s = max(0, int(round(seconds)))
    if s < 60:
        return f"{s}s"
    m, rem = divmod(s, 60)
    if m < 60:
        return f"{m}m{rem:02d}s"
    h, m = divmod(m, 60)
    return f"{h}h{m:02d}m"


def cleanup_sqlite_fallback(codex_home: Path, state_db: Path | None, thread_ids: list[str]) -> None:
    """Clean residual rows from state_*.sqlite, thread_history_*.sqlite, and session_index.jsonl."""
    if not thread_ids:
        return
    id_set = set(thread_ids)

    if state_db is not None:
        conn = sqlite3.connect(str(state_db), timeout=15.0)
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            existing_tables = {
                r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            with conn:
                for tid in thread_ids:
                    if "thread_spawn_edges" in existing_tables:
                        conn.execute(
                            "DELETE FROM thread_spawn_edges WHERE child_thread_id = ? OR parent_thread_id = ?",
                            (tid, tid),
                        )
                    if "thread_read_receipts" in existing_tables:
                        conn.execute("DELETE FROM thread_read_receipts WHERE thread_id = ?", (tid,))
                    if "session_model_ids" in existing_tables:
                        conn.execute("DELETE FROM session_model_ids WHERE session_id = ?", (tid,))
                    conn.execute("DELETE FROM threads WHERE id = ?", (tid,))
        finally:
            conn.close()

    for hist_db in find_history_dbs(codex_home):
        hconn = sqlite3.connect(str(hist_db), timeout=15.0)
        try:
            htables = {
                r[0] for r in hconn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            with hconn:
                for tid in thread_ids:
                    for tbl in (
                        "thread_items",
                        "thread_turns",
                        "thread_history_projection_state",
                        "thread_realtime_items",
                    ):
                        if tbl in htables:
                            hconn.execute(f"DELETE FROM {tbl} WHERE thread_id = ?", (tid,))
        finally:
            hconn.close()

    goal_db = codex_home / "goals_1.sqlite"
    if goal_db.is_file():
        check_local_databases(codex_home)
        with closing(sqlite3.connect(goal_db.as_uri() + "?mode=rw", uri=True, timeout=5)) as conn, conn:
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
            for table in ("thread_goal_continuation_deferrals", "thread_goals"):
                if table in tables:
                    conn.executemany(f"DELETE FROM {table} WHERE thread_id=?", [(tid,) for tid in id_set])
    markers = codex_home / "sessions" / ".codex-auto-goal-clears"
    if markers.is_dir() and not markers.is_symlink():
        for tid in id_set:
            if re.fullmatch(r"[0-9a-f-]{36}", tid):
                (markers / tid).unlink(missing_ok=True)

    # Clean session_index.jsonl if present
    idx_path = codex_home / "session_index.jsonl"
    if idx_path.is_file():
        kept_lines: list[str] = []
        changed = False
        for line in idx_path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True):
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                kept_lines.append(line)
                continue
            if isinstance(obj, dict) and obj.get("id") in id_set:
                changed = True
                continue
            kept_lines.append(line)
        if changed:
            tmp = idx_path.with_suffix(".jsonl.tmp")
            tmp.write_text("".join(kept_lines), encoding="utf-8")
            os.replace(tmp, idx_path)


def scan_codex_processes(codex_home: Path, proc_root: Path = Path("/proc")) -> list[tuple[int, str]]:
    """Find running codex / app-server processes owned by current user targeting codex_home."""
    return scan_codex_homes([codex_home], proc_root)[codex_home]


def scan_codex_homes(homes, proc_root: Path = Path("/proc")):
    """One fresh process snapshot per idle check, never reused across phases."""
    uid = os.getuid()
    self_pid = os.getpid()
    default_home = (Path.home() / ".codex").resolve()
    found = {home: [] for home in homes}
    targets = {home.resolve(): home for home in found}
    if not targets:
        return found
    if not proc_root.is_dir():
        raise RuntimeError("无法读取本机进程视图，停止维护。")
    native = {"codex", "Codex", "ChatGPT", "codex-code-mode-host"}

    def ambiguous(pid: int):
        for rows in found.values():
            rows.append((pid, "Codex 进程的 Home 无法确认"))

    for entry in proc_root.iterdir():
        if not entry.name.isdecimal() or int(entry.name) == self_pid:
            continue
        pid = int(entry.name)
        comm = ""
        try:
            comm = (entry / "comm").read_text(errors="replace").strip()
            status = (entry / "status").read_text(errors="replace")
            uid_line = next(line for line in status.splitlines() if line.startswith("Uid:"))
            if int(uid_line.split()[1]) != uid:
                continue
            if any(line.startswith("State:") and line.split()[1] == "Z" for line in status.splitlines()):
                continue
            cmdline = [os.fsdecode(part) for part in
                       (entry / "cmdline").read_bytes().split(b"\0") if part]
            try:
                exe_name = Path(os.readlink(entry / "exe").removesuffix(" (deleted)")).name
            except OSError:
                exe_name = comm
        except (FileNotFoundError, ProcessLookupError):
            continue
        except (OSError, ValueError, StopIteration, IndexError):
            if comm in native:
                ambiguous(pid)
            continue
        wrapper = (exe_name in {"node", "nodejs"} and len(cmdline) > 1
                   and Path(cmdline[1]).name in {"codex", "codex.js"})
        if comm not in native and exe_name not in native and not wrapper:
            continue

        try:
            env = (entry / "environ").read_bytes().split(b"\0")
            values = [os.fsdecode(token.partition(b"=")[2]) for token in env
                      if token.startswith(b"CODEX_HOME=")]
            if len(values) > 1:
                ambiguous(pid)
                continue
            raw = values[0] if values else ""
            home = Path(raw).expanduser() if raw else default_home
            if not home.is_absolute():
                home = (entry / "cwd").resolve(strict=True) / home
            target = targets.get(home.resolve())
        except (FileNotFoundError, ProcessLookupError):
            if entry.exists():
                ambiguous(pid)
            continue
        except (OSError, RuntimeError, ValueError):
            ambiguous(pid)
            continue
        if target is not None:
            found[target].append((pid, " ".join(cmdline[:4]) or comm))

    return {home: sorted(rows) for home, rows in found.items()}


def order_targets_for_deletion(targets: list[ThreadRecord]) -> list[ThreadRecord]:
    """Sort targets in dependency-safe & cascade-optimal order.

    Order:
      0. sidechat (delete attached threads BEFORE parent threads)
      1. review (guardian_review)
      2. ghost (missing rollout files)
      3. archived non-subagents, ordered fork-leaf before fork-ancestor so archived fork
         chains delete cleanly AND app-server cascades their archived subagents
      4. archived subagents (skipped in 0 ms when already cascaded via thread/deleted)
      5. active subagents, deepest spawn-child first (safe for nested subagent chains)
      6. main / fork_ancestor / other (explicit delete --allow-main only)
    """
    by_id = {r.id: r for r in targets}

    # Compute fork depth within targets so fork-children (higher depth) delete before fork-ancestors
    fork_depth_cache: dict[str, int] = {}

    def _fork_depth(tid: str, stack: set[str]) -> int:
        if tid in fork_depth_cache:
            return fork_depth_cache[tid]
        rec = by_id.get(tid)
        if rec is None or not rec.forked_from_id or rec.forked_from_id not in by_id or rec.forked_from_id in stack:
            fork_depth_cache[tid] = 0
            return 0
        stack.add(tid)
        d = 1 + _fork_depth(rec.forked_from_id, stack)
        stack.discard(tid)
        fork_depth_cache[tid] = d
        return d

    # Compute spawn depth within targets for active subagents (deepest child first)
    spawn_depth_cache: dict[str, int] = {}

    def _spawn_depth(tid: str, stack: set[str]) -> int:
        if tid in spawn_depth_cache:
            return spawn_depth_cache[tid]
        rec = by_id.get(tid)
        if rec is None or not rec.parent_ids:
            spawn_depth_cache[tid] = 0
            return 0
        stack.add(tid)
        best = 0
        for pid in rec.parent_ids:
            if pid in by_id and pid not in stack:
                best = max(best, 1 + _spawn_depth(pid, stack))
        stack.discard(tid)
        spawn_depth_cache[tid] = best
        return best

    def _sort_key(rec: ThreadRecord) -> tuple[int, int, int, str]:
        if rec.category == "sidechat":
            return (0, 0, -rec.updated_at, rec.id)
        if rec.category == "review":
            return (1, 0, -rec.updated_at, rec.id)
        if rec.category == "ghost":
            return (2, 0, -rec.updated_at, rec.id)
        if rec.category == "archived":
            is_sub = (
                rec.thread_source == "subagent"
                or rec.source.startswith('{"subagent"')
            )
            if not is_sub:
                return (3, -_fork_depth(rec.id, set()), -rec.updated_at, rec.id)
            return (4, -_spawn_depth(rec.id, set()), -rec.updated_at, rec.id)
        if rec.category == "subagent":
            return (5, -_spawn_depth(rec.id, set()), -rec.updated_at, rec.id)
        return (6, -_fork_depth(rec.id, set()), -rec.updated_at, rec.id)

    return sorted(targets, key=_sort_key)


def execute_thread_deletions(
    codex_home: Path,
    state_db: Path,
    codex_bin: Path | None,
    action: str,
    targets: list[ThreadRecord],
    *,
    json_mode: bool = False,
    before_commit=None,
) -> dict[str, Any]:
    """Delete targets directly via official `codex app-server` thread/delete RPC (no backup).

    Orders deletions by dependency (sidechats first, archived parents before archived
    subagents, fork-leaves before fork-ancestors) and skips items already cascade-deleted
    via `thread/deleted` notifications.
    """
    if not targets:
        return {
            "deleted": 0,
            "failed": [],
            "rpc_deleted": 0,
            "cascaded_skipped": 0,
            "fallback_deleted": 0,
        }

    homes = related_homes(codex_home)
    sessions_delete_journal.require_no_pending(homes)
    if len(homes) > 1:
        return execute_shared_deletions(codex_home, targets, before_commit=before_commit)
    require_idle_homes(homes)
    if before_commit is not None:
        before_commit()
    if homes != related_homes(codex_home) or state_db != local_state_db(codex_home):
        raise RuntimeError("关联 Home 或原始数据库已变化，请重新预览。")
    files = session_catalogs(homes)
    _, skipped, _ = verified_paths(homes, files, targets)
    if skipped:
        raise ValueError("无法核实将删除的会话：" + "、".join(skipped.values()))
    if codex_bin is None:
        raise RuntimeError(
            "未找到官方 Codex 可执行文件（请检查 CODEX_APP_SERVER_EXECUTABLE 或 --codex-bin）。"
        )

    require_idle_homes(homes)
    ordered = order_targets_for_deletion(targets)
    progress = ProgressReporter(sys.stderr if json_mode else sys.stdout, enabled=True)

    rpc_deleted: list[str] = []
    cascaded_deleted: list[str] = []
    rpc_failed: list[tuple[ThreadRecord, str]] = []
    seen_deleted: set[str] = set()
    total = len(ordered)
    t_del = time.monotonic()
    consecutive_transport_errors = 0
    restarts_used = 0
    max_restarts = 2
    aborted_reason: str | None = None

    progress.update(f"[1/2 删除] 正在启动 codex app-server（共 {total} 条待删除）...", force=True)

    client: AppServerClient | None = None
    try:
        client = AppServerClient(codex_bin, codex_home)
        client.__enter__()

        for idx, rec in enumerate(ordered, 1):
            # If this thread's parent was already deleted, give trailing thread/deleted
            # notifications a tiny 10ms window to arrive so we skip the redundant RPC!
            parent_already_deleted = any(pid in seen_deleted for pid in rec.parent_ids)
            client.drain_notifications(wait_seconds=0.01 if parent_already_deleted else 0.0)
            seen_deleted.update(client.deleted_notifications)

            if rec.id in seen_deleted:
                cascaded_deleted.append(rec.id)
                consecutive_transport_errors = 0
            else:
                try:
                    client.delete_thread(rec.id)
                    rpc_deleted.append(rec.id)
                    seen_deleted.add(rec.id)
                    client.drain_notifications(wait_seconds=0.0)
                    seen_deleted.update(client.deleted_notifications)
                    consecutive_transport_errors = 0
                except (TimeoutError, BrokenPipeError, OSError) as exc:
                    rpc_failed.append((rec, str(exc)))
                    consecutive_transport_errors += 1
                    progress.note(
                        f"[1/2 删除] 警告：{rec.id[:12]} 通信异常（{exc}）"
                    )
                    if consecutive_transport_errors >= 3 or restarts_used >= max_restarts:
                        aborted_reason = f"连续通信异常中止（已重启 {restarts_used} 次）：{exc}"
                        for rest in ordered[idx:]:
                            rpc_failed.append((rest, "因 app-server 连续异常已提前中止"))
                        break
                    restarts_used += 1
                    progress.note(f"[1/2 删除] 正在重启 codex app-server（第 {restarts_used}/{max_restarts} 次）...")
                    try:
                        client.__exit__(None, None, None)
                    except Exception:
                        pass
                    client = AppServerClient(codex_bin, codex_home)
                    client.__enter__()
                except Exception as exc:
                    # Check whether a trailing thread/deleted notification arrived right before the error
                    client.drain_notifications(wait_seconds=0.0)
                    seen_deleted.update(client.deleted_notifications)
                    if rec.id in seen_deleted:
                        cascaded_deleted.append(rec.id)
                        consecutive_transport_errors = 0
                    else:
                        rpc_failed.append((rec, str(exc)))
                        if client.proc is None or client.proc.poll() is not None:
                            consecutive_transport_errors += 1
                            if consecutive_transport_errors >= 3 or restarts_used >= max_restarts:
                                aborted_reason = f"app-server 异常退出中止：{exc}"
                                for rest in ordered[idx:]:
                                    rpc_failed.append((rest, "因 app-server 异常退出已提前中止"))
                                break
                            restarts_used += 1
                            progress.note(f"[1/2 删除] app-server 退出，正在重启（第 {restarts_used}/{max_restarts} 次）...")
                            try:
                                client.__exit__(None, None, None)
                            except Exception:
                                pass
                            client = AppServerClient(codex_bin, codex_home)
                            client.__enter__()
                        else:
                            consecutive_transport_errors = 0

            elapsed = max(0.001, time.monotonic() - t_del)
            rate = idx / elapsed
            eta = (total - idx) / rate if rate > 0 else 0.0
            pct = idx * 100.0 / total
            ok_total = len(rpc_deleted) + len(cascaded_deleted)
            skip_note = f"(级联跳过 {len(cascaded_deleted)})" if cascaded_deleted else ""
            progress.update(
                f"[1/2 删除] [{idx:>{len(str(total))}}/{total}] {pct:5.1f}% | "
                f"成功 {ok_total}{skip_note} 失败 {len(rpc_failed)} | "
                f"{rate:4.1f}/s | 已用 {_fmt_duration(elapsed)} 剩余 ~{_fmt_duration(eta)} | "
                f"{rec.category} {rec.id[:12]}",
                force=(idx == total or idx == 1),
            )
    except KeyboardInterrupt:
        progress.finish_line()
        progress.note(
            f"[已中断] 本轮已删除 {len(rpc_deleted) + len(cascaded_deleted)}/{total} 条"
            f"（RPC {len(rpc_deleted)}，级联跳过 {len(cascaded_deleted)}）。"
        )
        raise
    finally:
        if client is not None:
            try:
                client.__exit__(None, None, None)
            except Exception:
                pass
        progress.finish_line()

    ok_count = len(rpc_deleted) + len(cascaded_deleted)
    progress.note(
        f"[1/2 删除] 完成：成功 {ok_count}/{total}"
        f"（RPC {len(rpc_deleted)}，级联跳过 {len(cascaded_deleted)}），失败 {len(rpc_failed)}"
        f"（用时 {_fmt_duration(time.monotonic() - t_del)}）"
        + (f" — {aborted_reason}" if aborted_reason else "")
    )

    progress.update("[2/2 收尾] 校验数据库残留并更新 session_index.jsonl...", force=True)

    return _reconcile_deletions(
        codex_home, state_db, progress, rpc_deleted, cascaded_deleted, rpc_failed, aborted_reason,
    )


def _reconcile_deletions(
    codex_home: Path,
    state_db: Path,
    progress: ProgressReporter,
    rpc_deleted: list[str],
    cascaded_deleted: list[str],
    rpc_failed: list[tuple[ThreadRecord, str]],
    aborted_reason: str | None,
) -> dict[str, Any]:
    # Check which targeted IDs still remain in state_*.sqlite after official RPC
    conn = open_sqlite_ro(state_db)
    try:
        remaining_ids = {
            r[0]
            for r in conn.execute("SELECT id FROM threads")
        }
    finally:
        conn.close()

    # Handle missing-file ghost threads or residual rows that official RPC couldn't remove
    fallback_candidates: list[str] = []
    still_failed: list[dict[str, str]] = []
    for rec, err_msg in rpc_failed:
        if rec.id not in remaining_ids:
            cascaded_deleted.append(rec.id)
        elif not rec.rollout_exists and not aborted_reason:
            fallback_candidates.append(rec.id)
        else:
            still_failed.append({"id": rec.id, "error": err_msg})

    # Also clean up residual spawn edges / session_index entries for rpc_deleted IDs if any remain
    all_rpc_and_cascaded = list(dict.fromkeys(rpc_deleted + cascaded_deleted))
    residual_after_rpc = [tid for tid in all_rpc_and_cascaded if tid in remaining_ids]
    fallback_all = list(dict.fromkeys(fallback_candidates + residual_after_rpc))

    fallback_deleted: list[str] = []
    if fallback_all:
        running = scan_codex_processes(codex_home)
        if running and fallback_candidates:
            for tid in fallback_candidates:
                still_failed.append(
                    {
                        "id": tid,
                        "error": f"官方 RPC 无法删除缺文件幽灵会话，且检测到运行中的 Codex 进程 {running}，已跳过本地 SQLite 清理。",
                    }
                )
        else:
            cleanup_sqlite_fallback(codex_home, state_db, fallback_all)
            fallback_deleted = fallback_all

    # Also strip deleted IDs from session_index.jsonl if official RPC left them behind
    all_deleted = set(all_rpc_and_cascaded) | set(fallback_deleted)
    idx_path = codex_home / "session_index.jsonl"
    if idx_path.is_file() and all_deleted:
        kept: list[str] = []
        changed = False
        for line in idx_path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True):
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                kept.append(line)
                continue
            if obj.get("id") in all_deleted:
                changed = True
                continue
            kept.append(line)
        if changed:
            tmp = idx_path.with_suffix(".jsonl.tmp")
            tmp.write_text("".join(kept), encoding="utf-8")
            os.replace(tmp, idx_path)

    progress.finish_line()
    progress.note("[2/2 收尾] 校验完成。")

    return {
        "deleted": len(all_deleted),
        "rpc_deleted": len(set(rpc_deleted) - set(residual_after_rpc)),
        "cascaded_skipped": len(set(cascaded_deleted) - set(residual_after_rpc)),
        "fallback_deleted": len(fallback_deleted),
        "failed": still_failed,
    }


def session_roots(home: Path) -> set[Path]:
    return {(home / name).resolve() for name in ("sessions", "archived_sessions")}


def related_homes(home: Path) -> list[Path]:
    homes = [home]
    roots = session_roots(home)
    selected = selected_codex_home().resolve()
    known = set(managed_session_homes())
    if selected.is_dir():
        known.add(selected)
    remaining = {item: session_roots(item) for item in sorted(known - {home})}
    while peers := [item for item, paths in remaining.items() if roots & paths]:
        for item in peers:
            homes.append(item)
            roots.update(remaining.pop(item))
    return homes


def prune_scopes(home: Path) -> list[Path]:
    """Pick one indexed Home per independent library, with the current Home first."""
    seen: set[Path] = set()
    scopes = []
    for candidate in dict.fromkeys([home, *managed_session_homes()]):
        if candidate in seen:
            continue
        peers = related_homes(candidate)
        seen.update(peers)
        if indexed := next((peer for peer in peers if local_state_db(peer) is not None), None):
            scopes.append(indexed)
    return scopes


def check_local_databases(home: Path) -> None:
    config = home / "config.toml"
    if os.environ.get("CODEX_SQLITE_HOME") or (
        config.is_file() and "sqlite_home" in tomllib.loads(config.read_text(encoding="utf-8"))
    ):
        raise ValueError(f"请取消 SQLite 路径覆盖后操作：{home}")
    paths = [*home.glob("state_*.sqlite*"), *home.glob("thread_history_*.sqlite*"),
             *home.glob("goals_*.sqlite*"), home / "session_index.jsonl"]
    for path in paths:
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if not stat_mode.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError(f"索引和数据库必须是各 Home 的独立本地文件：{path}")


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


def atomic_json(path: Path, value: Any) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as stream:
        staged = Path(stream.name)
        try:
            json.dump(value, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
            staged.replace(path)
        finally:
            staged.unlink(missing_ok=True)


def execute_shared_deletions(home: Path, targets: list[ThreadRecord], *, before_commit=None) -> dict[str, Any]:
    affected = {}
    if targets:
        homes = related_homes(home)
        sessions_delete_journal.require_no_pending(homes)
        require_idle_homes(homes)
        with ExitStack() as locks:
            for item in sorted(homes):
                for tid in sorted({row.id for row in targets}):
                    locks.enter_context(lock_thread_writer(item, tid))
            if before_commit is not None:
                before_commit()
            if homes != related_homes(home):
                raise RuntimeError("关联 Home 已变化，请重新预览。")
            catalogs = session_catalogs(homes)
            paths, skipped, raw = verified_paths(homes, catalogs, targets)
            if skipped:
                raise ValueError("无法核实将删除的会话：" + "、".join(skipped.values()))
            # A peer without a local threads row can still have related metadata.
            for item in homes:
                roots = session_roots(item)
                affected[item] = [row.id for row in targets if row.id in raw[item] or (
                    row.rollout_exists and any(paths[row.id].is_relative_to(root) for root in roots)
                )]
            originals = {row.id: identity(paths[row.id]) for row in targets if row.rollout_exists}
            require_idle_homes(homes)
            journal = sessions_delete_journal.prepare(home, homes, paths, affected)
            require_idle_homes(homes)
            if homes != related_homes(home) or any(raw_pointers(item, paths) != raw[item] for item in homes):
                raise RuntimeError("关联 Home 或原始索引已变化，请重新预览。")
            for rec in order_targets_for_deletion(targets):
                path = paths[rec.id]
                if rec.rollout_exists:
                    if originals[rec.id] != identity(path):
                        raise RuntimeError(f"会话正文已变化，请重新预览：{rec.id}")
                    path.unlink()
                    sessions_delete_journal.sync_directory(path.parent)
            sessions_delete_journal.finish_new(home, related_homes(home), journal)
    return {
        "deleted": len(targets), "failed": [], "rpc_deleted": 0,
        "cascaded_skipped": 0, "fallback_deleted": 0, "shared_deleted": len(targets),
        "affected_homes": [str(item) for item, ids in affected.items() if ids],
    }


def _category_counts(records: list[ThreadRecord], *, empty: bool = False) -> dict[str, dict[str, int]]:
    stats: dict[str, dict[str, int]] = {
        cat: {"count": 0, "bytes": 0} for cat in CATEGORY_ORDER if (cat == "empty") == empty
    }
    for rec in records:
        stats[rec.category]["count"] += 1
        stats[rec.category]["bytes"] += rec.rollout_size
    return stats


def classified_libraries(homes, catalogs):
    from .sessions_empty import classify

    libraries = read_libraries(homes, catalogs)
    empty_paths = classify(homes, catalogs, libraries)
    return libraries, empty_paths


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


def cmd_prune_subagents_all(args: argparse.Namespace) -> int:
    scopes = prune_scopes(args.codex_home) if args.all_libraries else [args.codex_home]
    if args.execute and (approved := getattr(args, "approved_targets", None)) is not None:
        if approved.keys() != {str(home) for home in scopes}:
            raise RuntimeError("清理的 Home 范围已变化，请重新预览。")
    plans = []
    for scope in scopes:
        scoped = argparse.Namespace(**{**vars(args), "codex_home": scope})
        homes = related_homes(scope)
        catalogs = session_catalogs(homes)
        libraries = read_libraries(homes, catalogs)
        candidates: dict[str, ThreadRecord] = {}
        parents: dict[str, ThreadRecord] = {}
        descendants: dict[str, set[str]] = {}
        for _, records, children, _ in libraries.values():
            by_id = {row.id: row for row in records}
            for parent in records:
                if parent.category != "main":
                    continue
                for _, child in collect_descendant_subagents(
                    parent.id, by_id, children, include_sidechats=args.include_sidechats,
                ):
                    parents.setdefault(parent.id, parent)
                    descendants.setdefault(parent.id, set()).add(child.id)
                    previous = candidates.get(child.id)
                    if previous is None or (not previous.rollout_exists and child.rollout_exists):
                        candidates[child.id] = child
        targets = filter_shared_targets(scoped, list(candidates.values()), scope=(homes, catalogs, libraries))
        check_approval(scoped, scope, targets)
        allowed = {row.id for row in targets}
        for ids in descendants.values():
            ids.update(tid for tid, owner in scoped.review_owners.items() if owner in ids)
        summaries = [
            {"id": parent_id, "name": parents[parent_id].name,
             "target_ids": sorted(ids & allowed), "skipped_ids": sorted(ids - allowed),
             "review_count": len(ids & allowed & scoped.review_owners.keys())}
            for parent_id, ids in descendants.items()
        ]
        plans.append((scoped, targets, summaries))

    if args.execute:
        require_idle_homes(list(dict.fromkeys(
            home for scoped, targets, _ in plans if targets
            for home in related_homes(scoped.codex_home)
        )))
    results = []
    for scoped, targets, summaries in plans:
        result = {
            "codex_home": str(scoped.codex_home),
            "affected_homes": scoped.affected_homes,
            "parents": summaries,
            "target_count": len(targets),
            "review_count": sum(row.category == "review" for row in targets),
            "target_bytes": sum(row.rollout_size for row in targets),
            "skipped_shared": scoped.skipped_shared,
            "targets": [row.to_dict() for row in targets],
        }
        if not args.json:
            print(f"{scoped.codex_home} · {len(targets)} 条待清理 · {fmt_size(result['target_bytes'])}")
            print(f"  含附属 Guardian Review {result['review_count']} 条，保留主会话")
            for parent in summaries:
                print(f"  {parent['name'] or '(未命名)'} · {parent['id'][:12]}"
                      f" · 待清理 {len(parent['target_ids'])}（含审查 {parent['review_count']}）"
                      f" · 跳过 {len(parent['skipped_ids'])}")
        if args.execute:
            result.update(deleted=0, failed=[])
            if targets:
                result.update(execute_thread_deletions(
                    scoped.codex_home, find_state_db(scoped.codex_home),
                    resolve_codex_bin(scoped.codex_bin, scoped.codex_home),
                    "prune-subagents-all", targets, json_mode=args.json,
                    before_commit=lambda: recheck_deletion(scoped, targets),
                ))
            if not args.json:
                print(f"已删除 {result['deleted']} 条，失败 {len(result['failed'])} 条。")
                for item in result["failed"]:
                    print(f"  失败 {item['id']}: {item['error']}", file=sys.stderr)
        results.append(result)
    if args.json:
        print(json.dumps({
            "mode": "execute" if args.execute else "dry-run",
            "action": "prune-subagents",
            "target_count": sum(item["target_count"] for item in results),
            "libraries": results,
        }, ensure_ascii=False, indent=2))
    elif not args.execute:
        print("仅预览；加 -e 执行相同范围的清理。")
    return int(any(item.get("failed") for item in results))


def cmd_prune_subagents(args: argparse.Namespace) -> int:
    if args.batch:
        return cmd_prune_subagents_all(args)
    state_db, records, children_map, _parents = load_sessions(args.codex_home)
    by_id = {r.id: r for r in records}

    parent, shadowed = resolve_session_target(args.target, records, prefer_active_main=True)
    sub_pairs = collect_descendant_subagents(
        parent.id,
        by_id,
        children_map,
        include_sidechats=args.include_sidechats,
    )
    targets = filter_shared_targets(args, [rec for _depth, rec in sub_pairs])
    check_approval(args, args.codex_home, targets)
    depths = {rec.id: depth for depth, rec in sub_pairs}
    depths.update({tid: depths[owner] + 1 for tid, owner in args.review_owners.items()})
    sub_pairs = [(depths[rec.id], rec) for rec in targets]
    total_bytes = sum(r.rollout_size for r in targets)

    if not args.execute:
        if args.json:
            print(
                json.dumps(
                    {
                        "mode": "dry-run",
                        "action": "prune-subagents",
                        "query": args.target,
                        "review_count": sum(row.category == "review" for row in targets),
                        "parent": parent.to_dict(),
                        "shadowed_matches": [r.to_dict() for r in shadowed],
                        "target_count": len(targets),
                        "affected_homes": args.affected_homes,
                        "skipped_shared": args.skipped_shared,
                        "target_bytes": total_bytes,
                        "targets": [
                            {"depth": depth, **rec.to_dict()} for depth, rec in sub_pairs
                        ],
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0

        print("模式：预览（零修改）  |  指令：prune-subagents")
        print(
            f"已解析主会话：{parent.name or '(未命名)'}  →  {parent.id}\n"
            f"  分类={parent.category}  cwd={parent.cwd or '-'}  "
            f"updated={fmt_ts(parent.updated_at)}  主会话本体将严格保留"
        )
        if shadowed:
            print(
                f"  注：另有 {len(shadowed)} 条同名非在用主会话（"
                + ", ".join(f"{r.id[:12]}[{r.category}]" for r in shadowed)
                + "）已自动跳过。"
            )
        print("─" * 76)
        if not targets:
            print("该会话下没有可清理的关联子代理。")
            return 0
        reviews = sum(row.category == "review" for row in targets)
        print(f"待删除共 {len(targets)} 条（含附属 Guardian Review {reviews} 条，合计 {fmt_size(total_bytes)}）：")
        for depth, rec in sub_pairs:
            indent = "  " * depth
            nick = rec.agent_nickname or "-"
            role = rec.agent_role or "-"
            print(
                f"  {indent}↳ {rec.id}  [{rec.category}:{nick}/{role}]  "
                f"{fmt_size(rec.rollout_size):>9}  {fmt_ts(rec.updated_at)}  "
                f"{_truncate(rec.title, 40)}"
            )
        print(f"\n仅预览；确认后执行：codex-sessions prune-subagents {args.target} -e")
        return 0

    codex_bin = resolve_codex_bin(args.codex_bin, args.codex_home)
    result = execute_thread_deletions(
        args.codex_home,
        state_db,
        codex_bin,
        f"prune-subagents-{parent.name or parent.id[:8]}",
        targets,
        json_mode=args.json,
        before_commit=lambda: recheck_deletion(args, targets),
    )
    result["skipped_shared"] = args.skipped_shared
    if args.json:
        print(
            json.dumps(
                {
                    "mode": "execute",
                    "action": "prune-subagents",
                    "query": args.target,
                    "parent_id": parent.id,
                    "parent_name": parent.name,
                    **result,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0 if not result["failed"] else 1

    print(f"已解析主会话：{parent.name or '(未命名)'}  →  {parent.id}（主会话本体已保留）")
    if result["deleted"] == 0 and not result["failed"]:
        print("该会话下没有可清理的关联子代理。")
        return 0
    print(f"已删除 {result['deleted']} 条子代理及附属记录"
          + ("，已同步各 Home 索引。" if "shared_deleted" in result else "。"))
    if result["failed"]:
        for item in result["failed"]:
            print(f"  失败 {item['id']}: {item['error']}", file=sys.stderr)
        return 1
    return 0


def cmd_delete(args: argparse.Namespace) -> int:
    state_db, records, children_map, _parents = load_sessions(args.codex_home)
    by_id = {r.id: r for r in records}

    selected: dict[str, ThreadRecord] = {}
    for q in args.targets:
        rec, _ = resolve_session_target(q, records, prefer_active_main=False)
        if rec.category == "main" and not args.allow_main:
            raise PermissionError(
                f"拒绝删除在用主会话 '{rec.name or rec.id[:12]}' ({rec.id})；"
                "若确实要删除，请显式加上 --allow-main。"
            )
        selected[rec.id] = rec
        if args.with_subagents:
            for _depth, sub in collect_descendant_subagents(rec.id, by_id, children_map):
                selected[sub.id] = sub

    targets = filter_shared_targets(args, list(selected.values()))
    check_approval(args, args.codex_home, targets)
    total_bytes = sum(r.rollout_size for r in targets)

    if not args.execute:
        if args.json:
            print(
                json.dumps(
                    {
                        "mode": "dry-run",
                        "action": "delete",
                        "target_count": len(targets),
                        "affected_homes": args.affected_homes,
                        "skipped_shared": args.skipped_shared,
                        "target_bytes": total_bytes,
                        "targets": [r.to_dict() for r in targets],
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0
        print(f"模式：预览（零修改）  |  定向删除 {len(targets)} 条会话（{fmt_size(total_bytes)}）")
        for rec in targets:
            print(
                f"  [{rec.category:<8}] {rec.id}  name={rec.name or '-':<12}  "
                f"{fmt_size(rec.rollout_size):>9}  {_truncate(rec.title, 40)}"
            )
        print("\n仅预览；确认后加上 -e 执行。")
        return 0

    codex_bin = resolve_codex_bin(args.codex_bin, args.codex_home)
    result = execute_thread_deletions(
        args.codex_home, state_db, codex_bin, "delete", targets, json_mode=args.json,
        before_commit=lambda: recheck_deletion(args, targets),
    )
    result["skipped_shared"] = args.skipped_shared
    if args.json:
        print(json.dumps({"mode": "execute", "action": "delete", **result}, ensure_ascii=False, indent=2))
        return 0 if not result["failed"] else 1
    print(f"已定向删除 {result['deleted']} 条会话。")
    return 0 if not result["failed"] else 1


def cmd_vacuum(args: argparse.Namespace) -> int:
    from .sessions_vacuum import run

    return run(args)


def detect_target_provider(codex_home: Path, explicit: str | None = None) -> tuple[str, str]:
    """Resolve target model_provider from --provider, config.toml, or default 'openai'."""
    if explicit is not None and explicit.strip():
        return explicit.strip(), "--provider"
    cfg_path = codex_home / "config.toml"
    if cfg_path.is_file():
        try:
            data = tomllib.loads(cfg_path.read_text(encoding="utf-8", errors="replace"))
            prov = data.get("model_provider")
            if isinstance(prov, str) and prov.strip():
                return prov.strip(), "config.toml"
        except (OSError, tomllib.TOMLDecodeError):
            pass
    return "openai", "default"


def detect_current_account_id(codex_home: Path) -> str | None:
    """Best-effort read-only lookup of current ChatGPT account_id from auth.json (no secrets returned)."""
    auth_path = codex_home / "auth.json"
    if not auth_path.is_file():
        return None
    try:
        data = json.loads(auth_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    tokens = data.get("tokens")
    if isinstance(tokens, dict):
        acct = tokens.get("account_id")
        if isinstance(acct, str) and acct.strip():
            return acct.strip()
    acct = data.get("account_id")
    if isinstance(acct, str) and acct.strip():
        return acct.strip()
    return None


def _skip_ws_bytes(buf: bytes, pos: int, end: int) -> int:
    while pos < end and buf[pos] in (0x20, 0x09, 0x0A, 0x0D):
        pos += 1
    return pos


def _scan_json_string_end(buf: bytes, pos: int, end: int) -> int:
    """Given pos at opening '\"', return byte index immediately after closing '\"'."""
    if pos >= end or buf[pos] != 0x22:
        raise ValueError("expected JSON string")
    pos += 1
    while pos < end:
        b = buf[pos]
        if b == 0x5C:  # '\\'
            pos += 2
            continue
        if b == 0x22:  # '"'
            return pos + 1
        pos += 1
    raise ValueError("unterminated JSON string")


def _scan_json_value_end(buf: bytes, pos: int, end: int) -> int:
    """Given pos at start of a JSON value, return byte index immediately after it."""
    if pos >= end:
        raise ValueError("unexpected end of JSON value")
    b = buf[pos]
    if b == 0x22:  # '"'
        return _scan_json_string_end(buf, pos, end)
    if b in (0x7B, 0x5B):  # '{' or '['
        depth = 1
        pos += 1
        while pos < end and depth > 0:
            cur = buf[pos]
            if cur == 0x22:
                pos = _scan_json_string_end(buf, pos, end)
                continue
            if cur in (0x7B, 0x5B):
                depth += 1
            elif cur in (0x7D, 0x5D):
                depth -= 1
            pos += 1
        if depth != 0:
            raise ValueError("unterminated JSON container")
        return pos
    while pos < end and buf[pos] not in (0x2C, 0x7D, 0x5D, 0x20, 0x09, 0x0A, 0x0D):
        pos += 1
    return pos


def _find_payload_member_spans(
    line: bytes,
) -> list[tuple[str, int, int, int | None, int | None]]:
    """Locate direct members of root['payload'] as (key, key_start, val_end, prev_comma, next_comma)."""
    end = len(line)
    pos = _skip_ws_bytes(line, 0, end)
    if pos >= end or line[pos] != 0x7B:  # '{'
        raise ValueError("root is not a JSON object")
    pos += 1
    pos = _skip_ws_bytes(line, pos, end)
    if pos < end and line[pos] == 0x7D:  # empty root
        return []

    payload_open: int | None = None
    while pos < end:
        if line[pos] != 0x22:
            raise ValueError("expected root object key")
        k_end = _scan_json_string_end(line, pos, end)
        key_str = json.loads(line[pos:k_end].decode("utf-8"))
        pos = _skip_ws_bytes(line, k_end, end)
        if pos >= end or line[pos] != 0x3A:  # ':'
            raise ValueError("expected ':' in root object")
        pos = _skip_ws_bytes(line, pos + 1, end)
        if key_str == "payload" and pos < end and line[pos] == 0x7B:
            payload_open = pos
            break
        pos = _scan_json_value_end(line, pos, end)
        pos = _skip_ws_bytes(line, pos, end)
        if pos < end and line[pos] == 0x2C:  # ','
            pos = _skip_ws_bytes(line, pos + 1, end)
            continue
        break

    if payload_open is None:
        return []

    members: list[tuple[str, int, int, int | None, int | None]] = []
    pos = _skip_ws_bytes(line, payload_open + 1, end)
    if pos < end and line[pos] == 0x7D:  # empty payload
        return []

    prev_comma: int | None = None
    while pos < end:
        if line[pos] != 0x22:
            raise ValueError("expected payload key")
        key_start = pos
        key_end = _scan_json_string_end(line, pos, end)
        key_str = json.loads(line[key_start:key_end].decode("utf-8"))
        pos = _skip_ws_bytes(line, key_end, end)
        if pos >= end or line[pos] != 0x3A:
            raise ValueError("expected ':' in payload object")
        val_start = _skip_ws_bytes(line, pos + 1, end)
        val_end = _scan_json_value_end(line, val_start, end)
        after_val = _skip_ws_bytes(line, val_end, end)
        if after_val < end and line[after_val] == 0x2C:
            next_comma: int | None = after_val
            members.append((key_str, key_start, val_end, prev_comma, next_comma))
            prev_comma = after_val
            pos = _skip_ws_bytes(line, after_val + 1, end)
            continue
        if after_val < end and line[after_val] == 0x7D:
            members.append((key_str, key_start, val_end, prev_comma, None))
            return members
        raise ValueError("expected ',' or '}' in payload object")

    raise ValueError("unterminated payload object")


def build_patched_session_meta_line(
    raw_line: bytes,
    keys_to_remove: tuple[str, ...] = ("creator_account_id", "creator_user_id"),
) -> tuple[bytes | None, dict[str, Any]]:
    """Remove account-binding keys from session_meta.payload while preserving exact byte length.

    Returns (patched_line_bytes, removed_info) or (None, {}) if no change is needed.
    """
    if not raw_line:
        return None, {}
    obj = json.loads(raw_line.decode("utf-8"))
    if not isinstance(obj, dict) or obj.get("type") != "session_meta":
        return None, {}
    payload = obj.get("payload")
    if not isinstance(payload, dict):
        return None, {}

    target_set = set(keys_to_remove)
    present_keys = [k for k in keys_to_remove if k in payload]
    if not present_keys:
        return None, {}

    removed_info = {
        "removed_keys": present_keys,
        "creator_account_id": payload.get("creator_account_id"),
        "creator_user_id": payload.get("creator_user_id"),
    }

    expected_obj = copy.deepcopy(obj)
    for k in present_keys:
        expected_obj["payload"].pop(k, None)

    patched: bytes | None = None
    try:
        members = _find_payload_member_spans(raw_line)
        remove_indices = [i for i, m in enumerate(members) if m[0] in target_set]
        keep_indices = [i for i, m in enumerate(members) if m[0] not in target_set]
        if len(remove_indices) == len(present_keys) and keep_indices:
            first_kept = keep_indices[0]
            buf = bytearray(raw_line)
            for idx in remove_indices:
                _key, key_start, val_end, prev_comma, next_comma = members[idx]
                if idx < first_kept:
                    assert next_comma is not None
                    span_start, span_end = key_start, next_comma + 1
                else:
                    assert prev_comma is not None
                    span_start, span_end = prev_comma, val_end
                buf[span_start:span_end] = b" " * (span_end - span_start)
            patched = bytes(buf)
    except Exception:
        patched = None

    if patched is None:
        if raw_line.endswith(b"\r\n"):
            eol = b"\r\n"
        elif raw_line.endswith(b"\n"):
            eol = b"\n"
        else:
            eol = b""
        orig_body_len = len(raw_line) - len(eol)
        compact = json.dumps(
            expected_obj, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        pad = orig_body_len - len(compact)
        if pad < 0 or not compact.endswith(b"}"):
            raise ValueError(
                f"无法在不改变行长度的前提下修改 session_meta（原长={orig_body_len}, 新长={len(compact)}）"
            )
        patched = compact[:-1] + (b" " * pad) + b"}" + eol

    if len(patched) != len(raw_line):
        raise ValueError(
            f"行长度校验失败（原={len(raw_line)}, 新={len(patched)}）"
        )
    parsed_new = json.loads(patched.decode("utf-8"))
    if parsed_new != expected_obj:
        raise ValueError("改写后的 JSON 语义校验与预期不一致")
    new_payload = parsed_new.get("payload", {})
    for k in target_set:
        if k in new_payload:
            raise ValueError(f"未能移除字段 {k}")

    return patched, removed_info


def patch_rollout_line1_inplace(rollout_path: Path) -> dict[str, Any]:
    """Patch line 1 (session_meta) of a rollout JSONL file in-place with zero byte-offset shift."""
    orig_size = rollout_path.stat().st_size
    with rollout_path.open("rb") as fh:
        line1 = fh.readline()
        line2 = fh.readline()

    patched_line1, info = build_patched_session_meta_line(line1)
    if patched_line1 is None:
        return {"changed": False}

    with rollout_path.open("r+b") as fh:
        fh.seek(0)
        fh.write(patched_line1)
        fh.flush()
        os.fsync(fh.fileno())

    new_size = rollout_path.stat().st_size
    if new_size != orig_size:
        raise RuntimeError(
            f"原地写回后文件大小变化（{orig_size} -> {new_size}）：{rollout_path}"
        )
    with rollout_path.open("rb") as fh:
        check1 = fh.readline()
        check2 = fh.readline()
    if len(check1) != len(line1) or check2 != line2:
        raise RuntimeError(f"原地写回后第 1/2 行偏移发生变化：{rollout_path}")
    json.loads(check1.decode("utf-8"))
    if check2.strip():
        json.loads(check2.decode("utf-8"))
    return {"changed": True, **info}


def scan_session_index_issues(codex_home: Path) -> dict[str, Any]:
    """Inspect session_index.jsonl for NUL-corrupted, blank, or invalid JSON lines."""
    idx_path = codex_home / "session_index.jsonl"
    if not idx_path.is_file():
        return {
            "exists": False,
            "path": str(idx_path),
            "total_lines": 0,
            "valid_lines": 0,
            "nul_lines": 0,
            "blank_lines": 0,
            "invalid_json_lines": 0,
            "bad_lines": 0,
        }
    raw = idx_path.read_bytes()
    lines = raw.splitlines(keepends=True)
    nul_lines = 0
    blank_lines = 0
    invalid_lines = 0
    valid_lines = 0
    for item in lines:
        if b"\x00" in item:
            nul_lines += 1
            continue
        stripped = item.strip()
        if not stripped:
            blank_lines += 1
            continue
        try:
            obj = json.loads(stripped.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            invalid_lines += 1
            continue
        if not isinstance(obj, dict):
            invalid_lines += 1
            continue
        valid_lines += 1
    bad_lines = nul_lines + blank_lines + invalid_lines
    return {
        "exists": True,
        "path": str(idx_path),
        "total_lines": len(lines),
        "valid_lines": valid_lines,
        "nul_lines": nul_lines,
        "blank_lines": blank_lines,
        "invalid_json_lines": invalid_lines,
        "bad_lines": bad_lines,
    }


def clean_session_index(codex_home: Path) -> dict[str, int]:
    """Atomically remove NUL-corrupted, blank, and invalid JSON lines from session_index.jsonl."""
    idx_path = codex_home / "session_index.jsonl"
    if not idx_path.is_file():
        return {"removed": 0, "kept": 0}
    raw = idx_path.read_bytes()
    kept: list[bytes] = []
    removed = 0
    for item in raw.splitlines(keepends=True):
        if b"\x00" in item or not item.strip():
            removed += 1
            continue
        try:
            obj = json.loads(item.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            removed += 1
            continue
        if not isinstance(obj, dict):
            removed += 1
            continue
        if not item.endswith(b"\n"):
            item += b"\n"
        kept.append(item)
    if removed:
        tmp = idx_path.with_suffix(".jsonl.tmp")
        tmp.write_bytes(b"".join(kept))
        os.replace(tmp, idx_path)
    return {"removed": removed, "kept": len(kept)}


def scan_visibility_alignment(
    codex_home: Path,
    target_provider: str,
    *,
    active_only: bool = False,
    clear_account: bool = True,
    check_index: bool = True,
    catalog=None,
) -> dict[str, Any]:
    """Scan state_*.sqlite, rollout line-1 session_meta, and session_index.jsonl for visibility mismatches."""
    state_db = find_state_db(codex_home)
    conn = open_sqlite_ro(state_db)
    try:
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(threads)")}
        wanted = [
            "id",
            "name",
            "title",
            "cwd",
            "archived",
            "thread_source",
            "source",
            "rollout_path",
            "model_provider",
            "creator_account_id",
            "creator_user_id",
            "updated_at",
        ]
        select_exprs = [c if c in cols else f"NULL AS {c}" for c in wanted]
        where_sql = "WHERE COALESCE(archived, 0) = 0" if active_only else ""
        rows = conn.execute(
            f"SELECT {', '.join(select_exprs)} FROM threads {where_sql} ORDER BY updated_at DESC"
        ).fetchall()
    finally:
        conn.close()

    has_creator_account = "creator_account_id" in cols
    has_creator_user = "creator_user_id" in cols

    db_provider_fixes: list[dict[str, Any]] = []
    db_account_fixes: list[dict[str, Any]] = []
    rollout_fixes: list[dict[str, Any]] = []
    rollout_errors: list[dict[str, Any]] = []
    seen_rollouts: set[Path] = set()
    files = session_files(codex_home) if catalog is None else catalog

    for row in rows:
        tid = row["id"]
        archived = int(row["archived"] or 0)
        cur_prov = row["model_provider"] or ""
        cur_acct = row["creator_account_id"]
        cur_user = row["creator_user_id"]
        raw_path = row["rollout_path"] or ""
        path, _ = indexed_rollout(raw_path, files.get(tid, []))
        rpath_str = str(path) if path else ""
        label = row["name"] or _truncate((row["title"] or "").replace("\n", " "), 32) or tid[:12]
        entry_meta = {
            "id": tid,
            "name": row["name"],
            "label": label,
            "cwd": row["cwd"] or "",
            "archived": archived,
            "thread_source": row["thread_source"] or "",
            "source": row["source"] or "",
            "model_provider": cur_prov,
            "creator_account_id": cur_acct,
            "creator_user_id": cur_user,
            "rollout_path": rpath_str,
        }

        if cur_prov != target_provider:
            db_provider_fixes.append(entry_meta)
        if clear_account and (cur_acct is not None or cur_user is not None):
            db_account_fixes.append(entry_meta)

        if clear_account and rpath_str:
            rpath = Path(rpath_str)
            if rpath.is_file() and rpath not in seen_rollouts:
                seen_rollouts.add(rpath)
                try:
                    with rpath.open("rb") as fh:
                        line1 = fh.readline()
                    patched, info = build_patched_session_meta_line(line1)
                    if patched is not None:
                        rollout_fixes.append({**entry_meta, **info})
                except Exception as exc:
                    rollout_errors.append(
                        {"id": tid, "label": label, "rollout_path": rpath_str, "error": str(exc)}
                    )

    index_issues = (
        scan_session_index_issues(codex_home)
        if check_index
        else {
            "exists": (codex_home / "session_index.jsonl").is_file(),
            "path": str(codex_home / "session_index.jsonl"),
            "total_lines": 0,
            "valid_lines": 0,
            "nul_lines": 0,
            "blank_lines": 0,
            "invalid_json_lines": 0,
            "bad_lines": 0,
        }
    )

    return {
        "state_db": state_db,
        "has_creator_account": has_creator_account,
        "has_creator_user": has_creator_user,
        "total_scanned": len(rows),
        "db_provider_fixes": db_provider_fixes,
        "db_account_fixes": db_account_fixes,
        "rollout_fixes": rollout_fixes,
        "rollout_errors": rollout_errors,
        "index_issues": index_issues,
    }


def _split_active_archived(items: list[dict[str, Any]]) -> tuple[int, int]:
    active = sum(1 for item in items if not item.get("archived"))
    return active, len(items) - active


def cmd_align(args: argparse.Namespace, *, catalog=None) -> int:
    target_provider, provider_source = detect_target_provider(args.codex_home, args.provider)
    current_acct = detect_current_account_id(args.codex_home)
    clear_account = not args.keep_account
    check_index = not args.no_index

    scan = scan_visibility_alignment(
        args.codex_home,
        target_provider,
        active_only=args.active_only,
        clear_account=clear_account,
        check_index=check_index,
        catalog=catalog,
    )
    state_db: Path = scan["state_db"]
    db_prov = scan["db_provider_fixes"]
    db_acct = scan["db_account_fixes"]
    roll_fixes = scan["rollout_fixes"]
    roll_errs = scan["rollout_errors"]
    idx_issues = scan["index_issues"]

    total_fixes = len(db_prov) + len(db_acct) + len(roll_fixes) + int(idx_issues["bad_lines"])

    if not args.execute:
        if args.json:
            print(
                json.dumps(
                    {
                        "mode": "dry-run",
                        "action": "align",
                        "codex_home": str(args.codex_home),
                        "state_db": str(state_db),
                        "target_provider": target_provider,
                        "provider_source": provider_source,
                        "current_account_id": current_acct,
                        "active_only": args.active_only,
                        "clear_account": clear_account,
                        "check_index": check_index,
                        "total_scanned": scan["total_scanned"],
                        "total_pending_fixes": total_fixes,
                        "db_provider_fixes": db_prov,
                        "db_account_fixes": db_acct,
                        "rollout_fixes": roll_fixes,
                        "rollout_errors": roll_errs,
                        "index_issues": idx_issues,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 1 if roll_errs else 0

        prov_a, prov_ar = _split_active_archived(db_prov)
        acct_a, acct_ar = _split_active_archived(db_acct)
        roll_a, roll_ar = _split_active_archived(roll_fixes)

        print("模式：预览（零修改）  |  指令：align（会话可见性对齐）")
        print(f"Codex 目录：{args.codex_home}  (DB: {state_db.name}, 扫描 {scan['total_scanned']} 条)")
        print(f"目标 model_provider：{target_provider}（来源：{provider_source}）")
        print(f"当前登录 account_id：{current_acct or '未检测到'}")
        print(f"处理范围：{'仅活跃会话' if args.active_only else '活跃 + 归档会话'}  |  旧账号解绑：{'启用' if clear_account else '跳过(--keep-account)'}")
        print("─" * 76)
        print(f"  DB model_provider 需对齐      : {len(db_prov):>4} 条（活跃 {prov_a} / 归档 {prov_ar}）")
        print(f"  DB 旧账号绑定需清除           : {len(db_acct):>4} 条（活跃 {acct_a} / 归档 {acct_ar}）")
        print(f"  Rollout 第 1 行账号绑定需清除 : {len(roll_fixes):>4} 个（活跃 {roll_a} / 归档 {roll_ar}，原地等长无损）")
        if check_index:
            print(
                f"  session_index.jsonl 异常行    : {idx_issues['bad_lines']:>4} 行"
                f"（NUL={idx_issues['nul_lines']} / 空行={idx_issues['blank_lines']} / 坏JSON={idx_issues['invalid_json_lines']}）"
            )

        if roll_errs:
            print(f"\n警告：有 {len(roll_errs)} 个 rollout 第 1 行检查失败：", file=sys.stderr)
            for err in roll_errs[:10]:
                print(f"  - {err['id'][:12]} ({err['label']}): {err['error']}", file=sys.stderr)

        combined: dict[str, dict[str, Any]] = {}
        for item in db_prov:
            combined.setdefault(item["id"], {**item, "reasons": []})["reasons"].append(
                f"provider:{item['model_provider'] or '-'}→{target_provider}"
            )
        for item in db_acct:
            combined.setdefault(item["id"], {**item, "reasons": []})["reasons"].append("db_account")
        for item in roll_fixes:
            combined.setdefault(item["id"], {**item, "reasons": []})["reasons"].append("rollout_meta")

        if combined:
            sample = list(combined.values())[:15]
            print(f"\n待对齐会话样本（显示 {len(sample)} / {len(combined)} 条）：")
            for item in sample:
                tag = "归档" if item["archived"] else (item["thread_source"] or "active")
                print(
                    f"  • [{tag:<12}] {item['id'][:12]}  {item['label']:<18}  "
                    f"{', '.join(item['reasons'])}  {item['cwd'] or '-'}"
                )

        if total_fixes == 0 and not roll_errs:
            print("\n所有会话可见性已对齐，无需修复。")
        else:
            extra_flags: list[str] = []
            if args.provider:
                extra_flags.append(f"--provider {target_provider}")
            if args.active_only:
                extra_flags.append("--active-only")
            if args.keep_account:
                extra_flags.append("--keep-account")
            if args.no_index:
                extra_flags.append("--no-index")
            flag_str = (" " + " ".join(extra_flags)) if extra_flags else ""
            print(f"\n仅预览；确认无误后执行：codex-sessions align -e{flag_str}")
        return 1 if roll_errs else 0

    if total_fixes == 0 and not roll_errs:
        if args.json:
            print(
                json.dumps(
                    {
                        "mode": "execute",
                        "action": "align",
                        "codex_home": str(args.codex_home),
                        "target_provider": target_provider,
                        "db_provider_updated": 0,
                        "db_account_cleared": 0,
                        "rollouts_patched": 0,
                        "rollout_failed": [],
                        "index_removed_lines": 0,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            print("所有会话可见性已对齐，无需修复。")
        return 0

    return _apply_alignment(args, scan, target_provider, provider_source)


def _apply_alignment(args, scan, target_provider: str, provider_source: str) -> int:
    state_db = scan["state_db"]
    clear_account = not args.keep_account
    check_index = not args.no_index
    db_prov = scan["db_provider_fixes"]
    db_acct = scan["db_account_fixes"]
    roll_fixes = scan["rollout_fixes"]
    roll_errs = scan["rollout_errors"]
    idx_issues = scan["index_issues"]
    # Execute Phase 1: SQLite updates in a single transaction
    db_provider_updated = 0
    db_account_cleared = 0
    if db_prov or db_acct:
        conn = sqlite3.connect(str(state_db), timeout=15.0)
        try:
            conn.execute("PRAGMA busy_timeout = 15000")
            active_clause = " AND COALESCE(archived, 0) = 0" if args.active_only else ""
            with conn:
                if db_prov:
                    cur = conn.execute(
                        f"UPDATE threads SET model_provider = ? "
                        f"WHERE COALESCE(model_provider, '') != ?{active_clause}",
                        (target_provider, target_provider),
                    )
                    db_provider_updated = max(0, cur.rowcount)
                if clear_account and db_acct:
                    set_parts: list[str] = []
                    where_parts: list[str] = []
                    if scan["has_creator_account"]:
                        set_parts.append("creator_account_id = NULL")
                        where_parts.append("creator_account_id IS NOT NULL")
                    if scan["has_creator_user"]:
                        set_parts.append("creator_user_id = NULL")
                        where_parts.append("creator_user_id IS NOT NULL")
                    if set_parts:
                        cur = conn.execute(
                            f"UPDATE threads SET {', '.join(set_parts)} "
                            f"WHERE ({' OR '.join(where_parts)}){active_clause}"
                        )
                        db_account_cleared = max(0, cur.rowcount)
            qc = conn.execute("PRAGMA quick_check(1)").fetchone()
            if qc is None or qc[0] != "ok":
                raise RuntimeError(f"SQLite PRAGMA quick_check 异常：{qc}")
        finally:
            conn.close()

    # Execute Phase 2: Lossless byte-exact in-place patch of rollout line 1
    rollouts_patched = 0
    rollout_failed: list[dict[str, str]] = list(
        {"id": e["id"], "rollout_path": e["rollout_path"], "error": e["error"]}
        for e in roll_errs
    )
    for item in roll_fixes:
        rpath = Path(item["rollout_path"])
        try:
            res = patch_rollout_line1_inplace(rpath)
            if res.get("changed"):
                rollouts_patched += 1
        except Exception as exc:
            rollout_failed.append(
                {"id": item["id"], "rollout_path": str(rpath), "error": str(exc)}
            )

    # Execute Phase 3: Clean session_index.jsonl
    index_removed = 0
    if check_index and idx_issues["bad_lines"] > 0:
        index_removed = clean_session_index(args.codex_home)["removed"]

    if args.json:
        print(
            json.dumps(
                {
                    "mode": "execute",
                    "action": "align",
                    "codex_home": str(args.codex_home),
                    "target_provider": target_provider,
                    "provider_source": provider_source,
                    "db_provider_updated": db_provider_updated,
                    "db_account_cleared": db_account_cleared,
                    "rollouts_patched": rollouts_patched,
                    "rollout_failed": rollout_failed,
                    "index_removed_lines": index_removed,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 1 if rollout_failed else 0

    print(f"模式：执行  |  指令：align（目标 provider={target_provider}）")
    print(f"  ✓ DB model_provider 对齐   : {db_provider_updated} 条")
    print(f"  ✓ DB 旧账号绑定清除        : {db_account_cleared} 条")
    print(f"  ✓ Rollout 第 1 行无损修复  : {rollouts_patched} 个")
    print(f"  ✓ session_index 异常行清理 : {index_removed} 行")
    if rollout_failed:
        print(f"\n失败 {len(rollout_failed)} 个 rollout 文件：", file=sys.stderr)
        for item in rollout_failed[:10]:
            print(f"  - {item['id'][:12]} ({item['rollout_path']}): {item['error']}", file=sys.stderr)
        return 1
    print("\n说明：修复已立即生效；在其他工作目录运行 `codex resume --all` 可查看跨目录的全部主会话。")
    return 0


SHARED_SESSION_DIRS = ("sessions", "archived_sessions")


def _session_tree(root: Path) -> list[Path]:
    if not root.exists():
        return []
    files = []

    def fail(error: OSError) -> None:
        raise error

    for directory, dirs, names in os.walk(root, onerror=fail, followlinks=False):
        for name in dirs + names:
            path = Path(directory) / name
            mode = path.lstat().st_mode
            if stat_mode.S_ISREG(mode):
                files.append(path.relative_to(root))
            elif not stat_mode.S_ISDIR(mode):
                raise ValueError(f"会话树包含链接或特殊文件：{path}")
    return files


def _sync_plan(source: Path, targets: list[Path]) -> list[tuple[Path, Path, list[Path]]]:
    plans = []
    seen: dict[Path, Path] = {}
    for name in SHARED_SESSION_DIRS:
        root = source / name
        if root.is_symlink() or (root.exists() and not root.is_dir()):
            raise ValueError(f"共享源须为实际目录：{root}")
        seen.update((root / rel, root / rel) for rel in _session_tree(root))
        for home in targets:
            entry = home / name
            if entry.is_symlink():
                if entry.resolve() != root:
                    raise ValueError(f"已有链接指向其他位置：{entry}")
                continue
            if entry.exists() and not entry.is_dir():
                raise ValueError(f"目标不是目录：{entry}")
            additions = []
            for rel in _session_tree(entry):
                dest = root / rel
                previous = seen.get(dest)
                if previous is not None:
                    if not filecmp.cmp(previous, entry / rel, shallow=False):
                        raise ValueError(f"会话文件内容冲突：{previous} 与 {entry / rel}")
                else:
                    seen[dest] = entry / rel
                    additions.append(rel)
            plans.append((entry, root, additions))
    # Existing source files already passed the tree walk. Only additions can
    # introduce a file/directory conflict. Check each ancestor once.
    checked = set()
    for dest, origin in seen.items():
        if dest == origin:
            continue
        for parent in dest.parents:
            if parent in checked:
                break
            if parent in seen or parent.is_file():
                raise ValueError(f"会话文件与目录冲突：{dest}")
            checked.add(parent)
        if dest.is_dir():
            raise ValueError(f"会话文件与目录冲突：{dest}")
    return plans


def _install_session_links(plans: list[tuple[Path, Path, list[Path]]]) -> list[Path]:
    backups = []
    for entry, root, additions in plans:
        root.mkdir(mode=0o700, exist_ok=True)
        for rel in additions:
            dest = root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=dest.parent, prefix=".sync-") as staged:
                shutil.copy2(entry / rel, staged.name)
                os.link(staged.name, dest)
        saved = None
        if entry.exists():
            backup = Path(tempfile.mkdtemp(prefix=".session-sync-backup-", dir=entry.parent))
            saved = backup / entry.name
            entry.rename(saved)
        try:
            entry.symlink_to(root, target_is_directory=True)
        except OSError:
            if saved is not None:
                saved.rename(entry)
            raise
        if saved is not None:
            if any(saved.iterdir()):
                backups.append(saved)
            else:
                saved.rmdir()
                saved.parent.rmdir()
    return backups


def linked_home_registry() -> Path:
    return state_home() / "codex-sessions" / "linked-homes.json"


def registered_homes() -> set[Path]:
    try:
        values = json.loads(linked_home_registry().read_text())
    except FileNotFoundError:
        return set()
    if not isinstance(values, list) or any(not isinstance(path, str) or not Path(path).is_absolute()
                                           for path in values):
        raise ValueError("共享 Home 记录无效")
    return {Path(path) for path in values if Path(path).is_dir() and not Path(path).is_symlink()}


def managed_session_homes() -> list[Path]:
    default = (Path.home() / ".codex").resolve()
    root = Path.home() / ".multicodex"
    if root.is_symlink():
        raise ValueError("~/.multicodex 必须是实际目录")
    children = (
        sorted(path.resolve() for path in root.iterdir()
               if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}", path.name)
               and path.is_dir() and not path.is_symlink())
        if root.is_dir() else []
    )
    return [home for home in dict.fromkeys([default, *children, *sorted(registered_homes())]) if home.is_dir()]


def require_idle_homes(homes: list[Path]) -> None:
    busy = []
    for home, running in scan_codex_homes(homes).items():
        if running:
            pids = ", ".join(str(pid) for pid, _ in running)
            busy.append(f"{home}（PID {pids}）")
    if busy:
        raise RuntimeError("请先退出以下 Home 的 Codex：" + "、".join(busy))


def local_state_db(home: Path) -> Path | None:
    try:
        return find_state_db(home)
    except FileNotFoundError:
        return None


def missing_session_ids(home: Path, catalog=None) -> set[str]:
    expected = set(session_files(home) if catalog is None else catalog)
    db = local_state_db(home)
    if db is None or not expected:
        return expected
    with closing(open_sqlite_ro(db)) as conn:
        return expected.difference(row[0] for row in conn.execute("SELECT id FROM threads"))


def repair_rollout_locations(home: Path, *, execute: bool, catalog=None) -> int:
    db = local_state_db(home)
    if db is None:
        return 0
    files = session_files(home) if catalog is None else catalog
    with closing(open_sqlite_ro(db)) as conn:
        rows = conn.execute("SELECT id, rollout_path, archived FROM threads").fetchall()
    fixes = []
    for tid, raw, archived in rows:
        if len(files.get(tid, [])) != 1:
            continue
        path, on_disk_archived = files[tid][0]
        if raw == str(path) and archived == on_disk_archived:
            continue
        if not raw or not Path(raw).is_file() or Path(raw).resolve() != path.resolve() or archived != on_disk_archived:
            fixes.append((str(path), int(on_disk_archived), tid))
    if execute and fixes:
        with closing(sqlite3.connect(db, timeout=5)) as conn, conn:
            columns = {row[1] for row in conn.execute("PRAGMA table_info(threads)")}
            conn.executemany("UPDATE threads SET rollout_path=?, archived=? WHERE id=?", fixes)
            if "archived_at" in columns:
                conn.executemany("UPDATE threads SET archived_at=NULL WHERE id=?",
                                 [(tid,) for _, flag, tid in fixes if not flag])
    return len(fixes)


def rebuild_session_index(home: Path, binary: Path, missing: set[str]) -> None:
    if not missing:
        return
    if os.environ.get("CODEX_SQLITE_HOME"):
        raise ValueError("请取消 CODEX_SQLITE_HOME 覆盖后更新本地索引")
    config = home / "config.toml"
    if config.exists() and "sqlite_home" in tomllib.loads(config.read_text(encoding="utf-8")):
        raise ValueError(f"请先取消 sqlite_home 覆盖：{config}")
    db = local_state_db(home)
    if db is not None:
        if db.is_symlink():
            raise ValueError(f"数据库须位于各自 Home 内：{db}")
        with sqlite3.connect(db, timeout=5) as conn:
            # Native Codex recreates a missing singleton in the pending state.
            conn.execute("DELETE FROM backfill_state WHERE id = 1")
    with AppServerClient(binary, home, timeout=120) as client:
        for archived in (False, True):
            client._rpc("thread/list", {"archived": archived, "limit": 100})
        deadline = time.monotonic() + 15
        while True:
            # Poll SQLite only. Validate the live library once backfill catches up.
            remaining = missing_session_ids(home, missing)
            if not remaining:
                remaining = missing_session_ids(home)
            if not remaining:
                return
            if time.monotonic() >= deadline:
                raise RuntimeError(f"{home} 仍缺少 {len(remaining)} 个会话索引："
                                   + ", ".join(sorted(remaining)[:3]))
            time.sleep(0.2)


def read_thread_names(home: Path) -> dict[str, dict[str, str]]:
    return {tid: rows[-1] for tid, rows in thread_names.history(home).items()}


def align_thread_names(home: Path, authoritative, local, *, execute: bool) -> int:
    db = local_state_db(home)
    if db is None or not authoritative:
        return 0
    with closing(open_sqlite_ro(db)) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(threads)")}
        if "name" not in columns:
            return 0
        rows = {}
        ids = list(authoritative)
        for start in range(0, len(ids), 400):
            chunk = ids[start:start + 400]
            marks = ",".join("?" for _ in chunk)
            rows.update(conn.execute(f"SELECT id, name FROM threads WHERE id IN ({marks})", chunk))
    index_updates = [
        entry for thread_id, entry in authoritative.items()
        if thread_id in rows and local.get(thread_id) != entry
    ]
    db_updates = [
        (entry["thread_name"], thread_id) for thread_id, entry in authoritative.items()
        if thread_id in rows and rows[thread_id] != entry["thread_name"]
    ]
    if execute and index_updates:
        index = home / "session_index.jsonl"
        if index.is_symlink():
            raise ValueError(f"会话名称索引须位于各自 Home 内：{index}")
        original = index.read_bytes() if index.exists() else b""
        if original and not original.endswith(b"\n"):
            original += b"\n"
        with tempfile.NamedTemporaryFile(dir=home, delete=False) as stream:
            staged = Path(stream.name)
            try:
                stream.write(original)
                for entry in index_updates:
                    stream.write((json.dumps(entry, ensure_ascii=False) + "\n").encode("utf-8"))
                stream.flush()
                staged.replace(index)
            finally:
                staged.unlink(missing_ok=True)
    if execute and db_updates:
        with closing(sqlite3.connect(db, timeout=5)) as conn, conn:
            conn.executemany("UPDATE threads SET name = ? WHERE id = ?", db_updates)
    return len({entry["id"] for entry in index_updates} | {thread_id for _, thread_id in db_updates})


def collect_thread_names(homes: list[Path]):
    histories = home_map(homes, thread_names.history)
    indexes = {h: {tid: rows[-1] for tid, rows in records.items()}
               for h, records in histories.items()}
    return indexes, thread_names.resolve(histories)


def scoped_thread_names(homes, catalogs):
    """Partition by physical rollout, including partly shared and independent libraries."""
    histories = home_map(homes, thread_names.history)
    grouped = {}
    for home, names in histories.items():
        for tid, rows in names.items():
            paths = catalogs[home].get(tid, [])
            if len(paths) == 1:
                grouped.setdefault((tid, paths[0][0].resolve()), {})[home] = {tid: rows}
    resolved = {key: thread_names.resolve(group).get(key[0]) for key, group in grouped.items()}
    for home in homes:
        local = {tid: rows[-1] for tid, rows in histories[home].items()}
        names = {}
        conflicts = 0
        for tid, paths in catalogs[home].items():
            if len(paths) != 1:
                continue
            key = (tid, paths[0][0].resolve())
            if key in resolved:
                if resolved[key] is None:
                    conflicts += 1
                else:
                    names[tid] = resolved[key]
        yield home, (local, names, conflicts)


GOAL_FIELDS = (
    "thread_id", "goal_id", "objective", "status", "token_budget", "tokens_used",
    "time_used_seconds", "created_at_ms", "updated_at_ms",
)


def read_goals(home: Path) -> dict[str, tuple[tuple, bool]]:
    db = home / "goals_1.sqlite"
    if not db.exists():
        return {}
    if db.is_symlink():
        raise ValueError(f"Goal 数据库必须是 Home 的本地文件：{db}")
    with closing(open_sqlite_ro(db)) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        if "thread_goals" not in tables:
            return {}
        deferred = set()
        if "thread_goal_continuation_deferrals" in tables:
            deferred = {row[0] for row in conn.execute("SELECT thread_id FROM thread_goal_continuation_deferrals")}
        return {row[0]: (tuple(row), row[0] in deferred)
                for row in conn.execute("SELECT " + ", ".join(GOAL_FIELDS) + " FROM thread_goals")}


def goal_revision(row: tuple) -> tuple[int, int]:
    # Lifecycle events can update an old Goal after a newer Goal was created in another Home.
    return row[-2], row[-1]


@dataclass(frozen=True)
class GoalClear:
    at_ms: int


def goal_clear_time(home: Path, tid: str) -> int:
    if not re.fullmatch(r"[0-9a-f-]{36}", tid):
        return -1
    path = home / "sessions" / ".codex-auto-goal-clears" / tid
    try:
        with path.open("rb") as stream:
            return max((int(line) for line in stream if line.strip().isdigit()), default=-1)
    except FileNotFoundError:
        return -1


def goal_lines(stream, path: Path, cache):
    # Cache only byte offsets, never prompts or Goal text. Re-read candidate events
    # against the current SQLite versions and clear markers on every invocation.
    if cache is None:
        yield from stream
        return
    info = os.fstat(stream.fileno())
    version = [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]
    previous, updated = cache
    entry = previous.get(str(path))
    if (isinstance(entry, list) and len(entry) == 2 and entry[0] == version
            and isinstance(entry[1], list)
            and all(type(n) is int and 0 <= n < info.st_size for n in entry[1])):
        updated[str(path)] = entry
        for offset in entry[1]:
            stream.seek(offset)
            yield stream.readline()
        return
    offsets = []
    offset = 0
    for line in stream:
        if b"thread_goal_updated" in line or b"thread_goal_cleared" in line:
            offsets.append(offset)
            yield line
        offset += len(line)
    updated[str(path)] = [version, offsets]


def rollout_goal(path: Path, tid: str, existing: tuple[tuple, bool] | None, *, cleared_at: int = -1,
                 cache=None):
    """Recover a newer persisted Goal event if the original Home database is absent."""
    snapshot = existing if existing and existing[0][-2] > cleared_at else None
    from_rollout = False
    with path.open("rb") as stream:
        for line in goal_lines(stream, path, cache):
            if b"thread_goal_updated" not in line and b"thread_goal_cleared" not in line:
                continue
            try:
                event = json.loads(line)
                payload = event["payload"]
                if event["type"] != "event_msg" or payload.get("threadId") != tid:
                    continue
                kind = payload.get("type")
                if kind == "thread_goal_cleared":
                    timestamp = datetime.fromisoformat(event["timestamp"].replace("Z", "+00:00"))
                    stamp = int(timestamp.timestamp() * 1000)
                    if timestamp.tzinfo:
                        cleared_at = max(cleared_at, stamp)
                        if snapshot is not None and snapshot[0][-2] <= cleared_at:
                            snapshot, from_rollout = None, False
                    continue
                if kind != "thread_goal_updated":
                    continue
                goal = payload["goal"]
                if not isinstance(goal, dict) or goal.get("threadId") != tid:
                    continue
                objective, status = goal["objective"], goal["status"]
                created, updated = goal["createdAt"], goal["updatedAt"]
                budget, tokens, seconds = goal.get("tokenBudget"), goal["tokensUsed"], goal["timeUsedSeconds"]
                if not isinstance(objective, str) or status not in {
                    "active", "paused", "blocked", "usage_limited", "budget_limited", "complete"
                } or any(type(value) is not int or value < 0 for value in (created, updated, tokens, seconds)):
                    continue
                if budget is not None and (type(budget) is not int or budget < 0):
                    continue
                stamp = updated * 1000
                revision = (created, stamp)
                baseline = (snapshot[0][-2] // 1000, snapshot[0][-1]) if snapshot else (-1, -1)
                if updated < created or (created * 1000 <= cleared_at and (
                    snapshot is None or snapshot[0][-2] // 1000 != created
                )):
                    continue
                if revision < baseline or (revision == baseline and not from_rollout):
                    continue
                same_goal = snapshot is not None and snapshot[0][-2] // 1000 == created
                goal_id = snapshot[0][1] if same_goal else str(uuid.uuid5(uuid.NAMESPACE_URL, f"codex-goal/{tid}/{created}"))
                created_ms = snapshot[0][-2] if same_goal else created * 1000
                deferred = snapshot[1] if same_goal else False
                snapshot = (tid, goal_id, objective, status, budget, tokens, seconds, created_ms, stamp), deferred
                from_rollout = True
            except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
                continue
    return snapshot if snapshot is not None or cleared_at < 0 else GoalClear(cleared_at)


def collect_goals(homes: list[Path], thread_id: str | None = None, *, catalog=None, cache=None, catalogs=None):
    goals: dict[Path, tuple[tuple, bool]] = {}
    files_by_path = {}
    clears: dict[Path, int] = {}
    scanned = set()
    for home, rows in home_map(homes, read_goals).items():
        entries = catalogs[home] if catalogs is not None else (
            session_files(home) if catalog is None else catalog
        )
        # A reused catalog has the same active root, hence the same clear markers.
        shared = catalog is not None or catalogs is not None
        repeat = shared and id(entries) in scanned
        if shared:
            scanned.add(id(entries))
        for tid in rows if repeat else entries:
            files = entries.get(tid, ())
            if (thread_id is not None and tid != thread_id) or len(files) != 1:
                continue
            key = files[0][0].resolve() if catalog is None and catalogs is None else files[0][0]
            files_by_path[key] = tid
            if not repeat:
                clears[key] = max(clears.get(key, -1), goal_clear_time(home, tid))
            if tid not in rows:
                continue
            row, deferred = rows[tid]
            previous = goals.get(key)
            if previous is None or goal_revision(row) > goal_revision(previous[0]):
                goals[key] = row, deferred
            elif goal_revision(row) == goal_revision(previous[0]):
                if row != previous[0]:
                    raise ValueError(f"Goal 存在同时间的冲突记录：{tid}")
                goals[key] = row, deferred or previous[1]
    return {path: goal for path, tid in files_by_path.items()
            if (goal := rollout_goal(path, tid, goals.get(path), cleared_at=clears[path], cache=cache)) is not None}


@contextmanager
def lock_thread_writer(home: Path, thread_id: str):
    """Coordinate with Codex's native thread writer while updating local session indexes or Goal state."""
    thread_id = str(uuid.UUID(thread_id))
    directory = home / "thread-writer-locks"
    directory.mkdir(exist_ok=True)
    if directory.is_symlink():
        raise ValueError(f"会话写锁目录不能是软链接：{directory}")
    # Share the coordination lock while opening the thread lock. Codex takes
    # exclusive coordination before removing stale lock files.
    flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW
    try:
        with os.fdopen(os.open(directory / ".coordination.lock", flags, 0o600), "rb+") as guard:
            fcntl.flock(guard, fcntl.LOCK_SH | fcntl.LOCK_NB)
            with os.fdopen(os.open(directory / f"{thread_id}.lock", flags, 0o600), "rb+") as writer:
                fcntl.flock(writer, fcntl.LOCK_EX | fcntl.LOCK_NB)
                yield
    except BlockingIOError:
        raise RuntimeError(f"{home} 的会话 {thread_id} 正在写入或清理锁，暂不更新会话") from None


def sync_goals(home: Path, goals, binary: Path | None, *, execute: bool, activate: bool = False,
               lock_target_thread: bool = False, catalog=None) -> int:
    if not goals:
        return 0
    existing = read_goals(home)
    updates = []
    entries = session_files(home) if catalog is None else catalog
    for tid, files in entries.items():
        if len(files) != 1:
            continue
        path = files[0][0]
        goal = goals.get(path.resolve() if catalog is None else path)
        if goal is None:
            continue
        if isinstance(goal, GoalClear):
            current = existing.get(tid)
            if current is not None and current[0][-2] <= goal.at_ms:
                updates.append((tid, goal))
            continue
        row, deferred = goal
        if activate and row[3] == "usage_limited":
            row = (*row[:3], "active", *row[4:-1], max(row[-1] + 1, time.time_ns() // 1_000_000))
        if existing.get(tid) != (row, deferred):
            updates.append((row, deferred))
    if not execute or not updates:
        return len(updates)
    check_local_databases(home)
    db = home / "goals_1.sqlite"
    if not existing and (not lock_target_thread or not db.is_file()):
        if lock_target_thread:
            require_idle_homes([home])
        if binary is None:
            raise FileNotFoundError("找不到用于初始化 Goal 数据库的原生 Codex")
        with AppServerClient(binary, home, timeout=30):
            pass
    with closing(sqlite3.connect(db.as_uri() + "?mode=rw", uri=True, timeout=5)) as conn, conn:
        fields = ", ".join(GOAL_FIELDS)
        values = ", ".join("?" for _ in GOAL_FIELDS)
        columns = ", ".join(f"{field}=excluded.{field}" for field in GOAL_FIELDS[1:])
        for row, deferred in updates:
            tid = row if isinstance(deferred, GoalClear) else row[0]
            guard = lock_thread_writer(home, tid) if lock_target_thread else nullcontext()
            with guard:
                if isinstance(deferred, GoalClear):
                    deleted = conn.execute(
                        "DELETE FROM thread_goals WHERE thread_id=? AND created_at_ms<=?",
                        (tid, deferred.at_ms),
                    )
                    if deleted.rowcount:
                        conn.execute("DELETE FROM thread_goal_continuation_deferrals WHERE thread_id=?", (tid,))
                    if lock_target_thread:
                        conn.commit()
                    continue
                conn.execute(f"INSERT INTO thread_goals ({fields}) VALUES ({values}) "
                             f"ON CONFLICT(thread_id) DO UPDATE SET {columns} "
                             "WHERE (excluded.created_at_ms, excluded.updated_at_ms) >= "
                             "(thread_goals.created_at_ms, thread_goals.updated_at_ms)", row)
                saved = conn.execute("SELECT goal_id, updated_at_ms FROM thread_goals WHERE thread_id=?", (row[0],)).fetchone()
                if saved != (row[1], row[-1]):
                    continue
                if deferred:
                    conn.execute("INSERT OR IGNORE INTO thread_goal_continuation_deferrals VALUES (?)", (row[0],))
                else:
                    conn.execute("DELETE FROM thread_goal_continuation_deferrals WHERE thread_id=?", (row[0],))
                if lock_target_thread:
                    conn.commit()
    return len(updates)


def _scoped_rows(conn, query, column, ids):
    if ids is None:
        yield from conn.execute(query)
        return
    keys = sorted(ids)
    for start in range(0, len(keys), 500):
        batch = keys[start:start + 500]
        placeholders = ",".join("?" for _ in batch)
        clause = "AND" if " WHERE " in query else "WHERE"
        yield from conn.execute(f"{query} {clause} {column} IN ({placeholders})", batch)


def spawn_index_rows(db: Path, ids=None) -> tuple[dict, dict]:
    with closing(open_sqlite_ro(db)) as conn:
        conn.execute("BEGIN")
        rows = {row["id"]: dict(row) for row in
                _scoped_rows(conn, "SELECT * FROM threads", "id", ids)}
        edges = {
            child: (parent, status) for child, parent, status in
            _scoped_rows(conn, "SELECT child_thread_id, parent_thread_id, status "
                         "FROM thread_spawn_edges", "child_thread_id", ids)
        }
    return rows, edges


# Portable rollout metadata. Target-local account, project, pin and section fields
# use the destination schema defaults when a row is missing.
SPAWN_THREAD_FIELDS = (
    "id", "rollout_path", "created_at", "updated_at", "source", "model_provider",
    "cwd", "title", "sandbox_policy", "approval_mode", "tokens_used",
    "has_user_event", "archived", "archived_at", "git_sha", "git_branch",
    "git_origin_url", "cli_version", "first_user_message", "agent_nickname",
    "agent_role", "model", "reasoning_effort", "agent_path", "created_at_ms",
    "updated_at_ms", "thread_source", "preview", "recency_at", "recency_at_ms",
    "history_mode", "name", "originator",
)


def plan_spawn_index(home: Path, root: str | None, *, catalog=None):
    files = session_files(home) if catalog is None else catalog
    edges = {}
    children: dict[str, set[str]] = {}
    for child, occurrences in files.items():
        for path, _ in occurrences:
            header = files.headers[path]
            if not header.valid_payload:
                raise ValueError(f"会话 rollout 头部无效：{child}")
            parent = header.spawn_parent
            if parent is not None:
                if not isinstance(parent, str):
                    raise ValueError(f"父会话 ID 格式无效：{child}")
                children.setdefault(parent, set()).add(child)

    pending = deque([root] if root else sorted(children))
    visited = set()
    while pending:
        parent = pending.popleft()
        if parent in visited:
            continue
        visited.add(parent)
        for child in sorted(children.get(parent, ())):
            if edges.setdefault(child, parent) != parent:
                raise ValueError(f"子代理存在多个父会话：{child}")
            pending.append(child)
    for child in edges:
        ancestors = {child}
        parent = edges[child]
        while parent in edges:
            if parent in ancestors:
                raise ValueError(f"子代理父子关系存在环：{child}")
            ancestors.add(parent)
            parent = edges[parent]
    nodes = set(edges) | set(edges.values())
    if root and not nodes:
        if root not in files or len(files[root]) != 1:
            raise ValueError(f"主会话 rollout 缺失或不唯一：{root}")
        return {}, edges
    for tid in nodes:
        if len(files.get(tid, ())) != 1:
            raise ValueError(f"会话树的 rollout 缺失或不唯一：{tid}")
    return {tid: files[tid][0] for tid in sorted(nodes)}, edges


def spawn_plan(home: Path, root: str | None, previous=None):
    if previous is None:
        catalog = session_files(home)
    else:
        old_catalog, old_files, old_edges = previous
        cache = {rollout_version(header.info): header for header in old_catalog.headers.values()}
        catalog = session_files(home, reuse=cache)
    files, edges = plan_spawn_index(home, root, catalog=catalog)
    if previous is not None:
        if files != old_files or edges != old_edges:
            raise RuntimeError("会话树范围已变化，请重新准备。")
        nodes = set(files) | ({root} if root else set())
        for tid in nodes:
            old_path = old_catalog[tid][0][0]
            path = catalog[tid][0][0]
            old, new = old_catalog.headers[old_path], catalog.headers[path]
            if (old_catalog.physical[old_path] != catalog.physical[path]
                    or rollout_version(old.info)[:2] != rollout_version(new.info)[:2]
                    or old.signature != new.signature or new.info.st_size < old.info.st_size
                    or (new.info.st_size == old.info.st_size
                        and rollout_version(old.info) != rollout_version(new.info))):
                raise RuntimeError(f"会话 rollout 已变化，请重新准备：{tid}")
    return catalog, files, edges


def repair_spawn_index(home: Path, root: str | None, *, execute: bool, plan=None) -> tuple[int, int]:
    check_local_databases(home)
    plan = spawn_plan(home, root) if plan is None else plan
    _, files, expected = plan
    if not expected:
        return 0, 0
    db = find_state_db(home)
    db_identity = identity(db, version=False)
    current_rows, current_edges = spawn_index_rows(db, files if root else None)
    missing = files.keys() - current_rows.keys()
    paths = {
        tid for tid, (path, archived) in files.items() if tid in current_rows
        and (Path(current_rows[tid]["rollout_path"]).resolve() != path.resolve()
             or current_rows[tid]["archived"] != int(archived))
    }
    absent_edges = expected.keys() - current_edges.keys()
    for child in expected.keys() & current_edges.keys():
        if current_edges[child][0] != expected[child]:
            raise ValueError(f"目标 Home 的父子关系与 rollout 冲突：{child}")
    if not (missing or paths or absent_edges) or not execute:
        return len(missing | paths), len(absent_edges)

    donor_rows = {}
    donor_edges = {}
    for peer in related_homes(home):
        if peer == home:
            continue
        check_local_databases(peer)
        peer_db = local_state_db(peer)
        if peer_db is None:
            continue
        rows, edges = spawn_index_rows(peer_db, missing | absent_edges if root else None)
        for tid in missing & rows.keys():
            path, _ = files[tid]
            if Path(rows[tid]["rollout_path"]).resolve() == path.resolve():
                donor_rows.setdefault(tid, rows[tid])
        for child in absent_edges & edges.keys():
            parent, status = edges[child]
            if parent == expected[child] and child in rows:
                path, _ = files[child]
                if Path(rows[child]["rollout_path"]).resolve() == path.resolve():
                    donor_edges.setdefault(child, (parent, status))
    if unresolved := (missing - donor_rows.keys()) | (absent_edges - donor_edges.keys()):
        raise ValueError(f"{home} 缺少可核对的原生索引记录：{', '.join(sorted(unresolved))}")

    with ExitStack() as locks:
        for tid in sorted(missing | paths | absent_edges):
            locks.enter_context(lock_thread_writer(home, tid))
        catalog, _, _ = spawn_plan(home, root, plan)
        if find_state_db(home) != db or identity(db, version=False) != db_identity:
            raise RuntimeError("目标会话索引已变化，请重新准备。")
        with closing(sqlite3.connect(db.as_uri() + "?mode=rw", uri=True, timeout=5)) as conn, conn:
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("BEGIN IMMEDIATE")
            for tid, (path, _) in files.items():
                if (path.resolve() != catalog.physical[path]
                        or rollout_version(path.lstat()) != rollout_version(catalog.headers[path].info)):
                    raise RuntimeError(f"会话 rollout 已变化，请重新准备：{tid}")
            columns = {row[1] for row in conn.execute("PRAGMA table_info(threads)")}
            for tid in sorted(missing):
                path, archived = files[tid]
                row = {**donor_rows[tid], "rollout_path": str(path), "archived": int(archived)}
                if not archived:
                    row["archived_at"] = None
                fields = [key for key in SPAWN_THREAD_FIELDS if key in columns and key in row]
                conn.execute(f"INSERT INTO threads ({', '.join(fields)}) "
                             f"VALUES ({', '.join('?' for _ in fields)}) ON CONFLICT(id) DO NOTHING",
                             [row[key] for key in fields])
            for tid in sorted(paths):
                path, archived = files[tid]
                old = current_rows[tid]
                conn.execute("UPDATE threads SET rollout_path=?, archived=?, "
                             "archived_at=CASE WHEN ? THEN archived_at ELSE NULL END "
                             "WHERE id=? AND rollout_path=? AND archived=?",
                             (str(path), int(archived), int(archived), tid,
                              old["rollout_path"], old["archived"]))
            for child, (parent, status) in sorted(donor_edges.items()):
                conn.execute("INSERT INTO thread_spawn_edges (parent_thread_id, child_thread_id, status) "
                             "VALUES (?, ?, ?) ON CONFLICT(child_thread_id) DO NOTHING",
                             (parent, child, status))
            for tid, (path, archived) in files.items():
                row = conn.execute("SELECT rollout_path, archived FROM threads WHERE id=?", (tid,)).fetchone()
                if row is None or Path(row[0]).resolve() != path.resolve() or row[1] != int(archived):
                    raise RuntimeError(f"校验目标会话索引失败：{tid}")
            for child, parent in expected.items():
                edge = conn.execute("SELECT parent_thread_id FROM thread_spawn_edges WHERE child_thread_id=?",
                                    (child,)).fetchone()
                if edge != (parent,):
                    raise RuntimeError(f"校验目标父子关系失败：{child}")
    return len(missing | paths), len(absent_edges)


HISTORY_TABLES = {
    "thread_turns": ("turn_id",),
    "thread_items": ("turn_id", "item_id"),
    "thread_realtime_items": ("item_id",),
    "thread_history_projection_state": (),
}


def history_layout(db: sqlite3.Connection) -> dict[str, tuple[str, ...]]:
    return {table: tuple(row[1] for row in db.execute(f"PRAGMA table_info({table})"))
            for table in HISTORY_TABLES}


def history_snapshot(db, tid, layout):
    return {
        table: {
            tuple(row[fields.index(key)] for key in keys): tuple(row)
            for row in db.execute(f"SELECT {', '.join(fields)} FROM {table} WHERE thread_id=?", (tid,))
        }
        for table, keys in HISTORY_TABLES.items() if (fields := layout[table])
    }


def projection_position(snapshot, layout):
    table = "thread_history_projection_state"
    row = snapshot.get(table, {}).get(())
    if row is None:
        return None
    return tuple(row[layout[table].index(key)]
                 for key in ("next_rollout_byte_offset", "next_rollout_ordinal"))


TURN_COMPLETION_FIELDS = (
    "completed_at", "duration_ms", "final_agent_item_id",
    "rollout_end_ordinal", "rollout_end_byte_offset",
)


def extends_history(previous, incoming, layout):
    old_pos = projection_position(previous, layout)
    new_pos = projection_position(incoming, layout)
    for table, rows in previous.items():
        if table == "thread_history_projection_state":
            continue
        for key, row in rows.items():
            candidate = incoming.get(table, {}).get(key)
            if candidate == row:
                continue
            if table != "thread_turns" or candidate is None or not old_pos or not new_pos:
                return False
            old = dict(zip(layout[table], row))
            new = dict(zip(layout[table], candidate))
            if old["status"] != "inProgress" or new["status"] not in {"completed", "failed", "interrupted"}:
                return False
            allowed = {"status", *TURN_COMPLETION_FIELDS}
            if new["status"] == "failed":
                allowed.add("error_json")
                try:
                    error = json.loads(new.get("error_json"))
                except (TypeError, ValueError):
                    return False
                if not isinstance(error, dict) or not isinstance(error.get("message"), str) or not error["message"].strip():
                    return False
            changed = {name for name in old if old[name] != new[name]}
            if changed - allowed or any(
                old[name] is not None for name in changed - {"status"}
            ):
                return False
            end_offset, end_ordinal = new.get("rollout_end_byte_offset"), new.get("rollout_end_ordinal")
            if not (
                type(end_offset) is int and old_pos[0] < end_offset <= new_pos[0]
                and type(end_ordinal) is int and old_pos[1] <= end_ordinal < new_pos[1]
                and type(new.get("completed_at")) is int
            ):
                return False
            final_item = new.get("final_agent_item_id")
            if final_item is not None and (*key, final_item) not in incoming.get("thread_items", {}):
                return False
    return True


def repair_spawn_history(home: Path, root: str | None, binary: Path | None, *, execute: bool, plan=None):
    if plan is not None and not plan[2]:
        return 0, 0
    if plan is None or execute:
        plan = spawn_plan(home, root, plan)
    catalog, files, expected = plan
    if not expected:
        return 0, 0
    repaired = conflicts = 0
    with ExitStack() as stack:
        donors = []
        for peer in related_homes(home):
            if peer == home or (state := local_state_db(peer)) is None:
                continue
            check_local_databases(peer)
            history = find_history_dbs(peer)
            if not history:
                continue
            with closing(open_sqlite_ro(state)) as conn:
                paths = dict(_scoped_rows(
                    conn, "SELECT id, rollout_path FROM threads WHERE history_mode='paginated'", "id",
                    expected,
                ))
            db = stack.enter_context(closing(open_sqlite_ro(history[0])))
            db.execute("BEGIN")
            donors.append((history[0].name, db, history_layout(db), paths))
        if not donors:
            return 0, 0

        targets = find_history_dbs(home)
        if not targets and execute:
            if binary is None:
                raise FileNotFoundError("找不到用于初始化历史库的原生 Codex")
            with AppServerClient(binary, home, timeout=15):
                pass
            catalog, files, expected = spawn_plan(home, root, plan)
            targets = find_history_dbs(home)
        if not targets:
            if execute:
                raise RuntimeError(f"原生 Codex 未建立历史库：{home}")
            return 0, 0

        target = targets[0]
        if execute:
            db = stack.enter_context(closing(sqlite3.connect(
                target.as_uri() + "?mode=rw", uri=True, timeout=5,
            )))
        else:
            db = stack.enter_context(closing(open_sqlite_ro(target)))
        layout = history_layout(db)
        state = find_state_db(home)
        with closing(open_sqlite_ro(state)) as conn:
            paginated = {row[0] for row in _scoped_rows(
                conn, "SELECT id FROM threads WHERE history_mode='paginated'", "id", expected,
            )}

        for tid in sorted(expected.keys() & paginated):
            path = files[tid][0]
            rollout = catalog.physical[path]
            info = rollout.stat()
            if rollout_version(info) != rollout_version(catalog.headers[path].info):
                conflicts += 1
                continue
            size = info.st_size
            previous = history_snapshot(db, tid, layout)
            old_pos = projection_position(previous, layout) or (0, 0)
            options = []
            for filename, donor, schema, paths in donors:
                if (filename != target.name or schema != layout or not paths.get(tid)
                        or Path(paths[tid]).resolve() != rollout):
                    continue
                incoming = history_snapshot(donor, tid, layout)
                pos = projection_position(incoming, layout)
                if (incoming.get("thread_items") and pos is not None
                        and old_pos[0] <= pos[0] <= size and old_pos[1] <= pos[1]
                        and (pos != old_pos or not previous.get("thread_items"))):
                    options.append((pos, incoming))
            if not options:
                continue
            _, incoming = max(options, key=lambda option: option[0])
            if (not extends_history(previous, incoming, layout) or any(
                    not extends_history(other, incoming, layout) for _, other in options)):
                conflicts += 1
                continue
            if not execute:
                repaired += 1
                continue
            with lock_thread_writer(home, tid), db:
                db.execute("BEGIN IMMEDIATE")
                if history_snapshot(db, tid, layout) != previous:
                    conflicts += 1
                    continue
                if path.resolve() != rollout or rollout_version(rollout.stat()) != rollout_version(info):
                    conflicts += 1
                    continue
                for table, rows in incoming.items():
                    fields = layout[table]
                    if table == "thread_history_projection_state":
                        db.execute(f"DELETE FROM {table} WHERE thread_id=?", (tid,))
                    additions = [
                        row for key, row in rows.items()
                        if table == "thread_history_projection_state" or key not in previous[table]
                    ]
                    if table == "thread_turns":
                        updates = [
                            row for key, row in rows.items()
                            if key in previous[table] and row != previous[table][key]
                        ]
                        if updates:
                            positions = [fields.index(name) for name in
                                         ("status", *TURN_COMPLETION_FIELDS, "error_json") if name in fields]
                            assignments = ", ".join(f"{fields[index]}=?" for index in positions)
                            db.executemany(
                                f"UPDATE thread_turns SET {assignments} WHERE thread_id=? AND turn_id=?",
                                [tuple(row[index] for index in positions) + (tid, row[fields.index("turn_id")])
                                 for row in updates],
                            )
                    if additions:
                        db.executemany(
                            f"INSERT INTO {table} ({', '.join(fields)}) "
                            f"VALUES ({', '.join('?' for _ in fields)})", additions,
                        )
                if history_snapshot(db, tid, layout) != incoming:
                    raise RuntimeError(f"校验子代理分页历史失败：{tid}")
            repaired += 1
    return repaired, conflicts


def cmd_repair_spawn_index(args: argparse.Namespace) -> int:
    if args.all_homes and args.thread_id:
        raise ValueError("--all 不能与会话 ID 同时使用")
    root = str(uuid.UUID(args.thread_id)) if args.thread_id else None
    homes = managed_session_homes() if args.all_homes else [args.codex_home]
    # During resume the target daemon is already running. Scoped repairs lock
    # only the changed threads. Whole-library writes still require idle peers.
    if args.execute and root is None:
        require_idle_homes(list(dict.fromkeys(peer for home in homes for peer in related_homes(home))))
    failed = False
    results = []
    for home in homes:
        try:
            check_local_databases(home)
            plan = spawn_plan(home, root)
            rows, edges = repair_spawn_index(home, root, execute=args.execute, plan=plan)
            history, conflicts = repair_spawn_history(
                home, root, resolve_codex_bin(args.codex_bin, home), execute=args.execute, plan=plan,
            )
            results.append({"codex_home": str(home), "thread_id": root, "rows": rows,
                            "edges": edges, "history": history, "conflicts": conflicts})
            if not args.json and (rows or edges or history or conflicts or root is None):
                mode = "已修复" if args.execute else "待修复"
                print(f"{home} · {mode}会话行 {rows}，父子关系 {edges}，分页历史 {history}，"
                      f"保留有冲突的历史 {conflicts}")
        except (ValueError, OSError, RuntimeError, sqlite3.Error) as exc:
            failed = True
            print(f"错误：{home} · {exc}", file=sys.stderr)
    if args.json:
        print(json.dumps(results, ensure_ascii=False))
    return 2 if failed else 0


def cmd_preserve_home(args: argparse.Namespace) -> int:
    source = args.codex_home
    target = (Path.home() / ".codex").resolve()
    if source == target or source.is_symlink() or not source.is_dir():
        raise ValueError("请选择独立的子 Home")
    for home in (source, target):
        check_local_databases(home)
    require_idle_homes([source])
    src_files, dst_files = session_files(source), session_files(target)
    for tid, entries in src_files.items():
        if len(entries) != 1 or len(dst_files.get(tid, [])) != 1:
            raise ValueError(f"会话未共享或不唯一，请先同步：{tid}")
        if entries[0][0].resolve() != dst_files[tid][0][0].resolve():
            raise ValueError(f"会话未共享，请先同步：{tid}")
    target_db = local_state_db(target)
    if target_db is None and not read_goals(source) and not find_history_dbs(source):
        return 0
    if target_db is None:
        raise ValueError("主 Home 缺少会话数据库")
    with closing(open_sqlite_ro(target_db)) as conn:
        target_ids = {row[0] for row in conn.execute("SELECT id FROM threads")}
    src_goals = read_goals(source)
    for tid in src_goals:
        if tid not in src_files:
            raise ValueError(f"Goal 缺少共享会话正文：{tid}")
        if tid not in target_ids:
            raise ValueError(f"主 Home 缺少 Goal 会话索引，请先同步：{tid}")
    goals = collect_goals([target, source]) if src_goals else {}
    binary = resolve_codex_bin(args.codex_bin, target)
    history = find_history_dbs(source)
    if history:
        target_history = find_history_dbs(target)
        if not target_history or target_history[0].name != history[0].name:
            raise ValueError("主 Home 历史数据库版本不一致")
        with closing(open_sqlite_ro(history[0])) as donor, closing(
            sqlite3.connect(target_history[0].as_uri() + "?mode=rw", uri=True, timeout=5)
        ) as dest:
            donor.execute("BEGIN")
            source_layout, target_layout = history_layout(donor), history_layout(dest)
            if source_layout != target_layout or any(not cols for cols in source_layout.values()):
                raise ValueError("分页历史结构不一致")
            ids = set()
            for table in HISTORY_TABLES:
                ids.update(row[0] for row in donor.execute(f"SELECT DISTINCT thread_id FROM {table}"))
            plans = []
            for tid in ids:
                if tid not in src_files or tid not in dst_files:
                    raise ValueError(f"分页历史缺少共享会话正文：{tid}")
                if tid not in target_ids:
                    raise ValueError(f"主 Home 缺少会话索引，请先同步：{tid}")
                old = history_snapshot(dest, tid, target_layout)
                new = history_snapshot(donor, tid, source_layout)
                old_pos = projection_position(old, target_layout) or (0, 0)
                new_pos = projection_position(new, source_layout) or (0, 0)
                if extends_history(new, old, source_layout) and all(
                    before >= after for before, after in zip(old_pos, new_pos)
                ):
                    continue
                if not extends_history(old, new, source_layout) or any(
                    after < before for before, after in zip(old_pos, new_pos)
                ):
                    raise ValueError(f"分页历史存在冲突：{tid}")
                if new_pos[0] > src_files[tid][0][0].stat().st_size:
                    raise ValueError(f"分页历史偏移超过会话文件：{tid}")
                plans.append((tid, old, new))
            with ExitStack() as locks:
                for tid, _, _ in sorted(plans):
                    locks.enter_context(lock_thread_writer(target, tid))
                with dest:
                    dest.execute("BEGIN IMMEDIATE")
                    for tid, old, new in plans:
                        if history_snapshot(dest, tid, target_layout) != old:
                            raise ValueError(f"主 Home 历史发生变化：{tid}")
                        for table, rows in new.items():
                            fields = target_layout[table]
                            if table == "thread_history_projection_state":
                                dest.execute(f"DELETE FROM {table} WHERE thread_id=?", (tid,))
                            if table == "thread_turns":
                                for key, row in rows.items():
                                    if key in old[table] and old[table][key] != row:
                                        positions = [fields.index(name) for name in
                                                     ("status", *TURN_COMPLETION_FIELDS, "error_json")
                                                     if name in fields]
                                        dest.execute(
                                            "UPDATE thread_turns SET " +
                                            ", ".join(f"{fields[pos]}=?" for pos in positions) +
                                            " WHERE thread_id=? AND turn_id=?",
                                            tuple(row[pos] for pos in positions) + (tid, key[0]),
                                        )
                            additions = [row for key, row in rows.items()
                                         if table == "thread_history_projection_state" or key not in old[table]]
                            if additions:
                                dest.executemany(f"INSERT INTO {table} ({', '.join(fields)}) VALUES "
                                                 f"({', '.join('?' for _ in fields)})", additions)
                        if history_snapshot(dest, tid, target_layout) != new:
                            raise ValueError(f"分页历史校验失败：{tid}")
    count = sync_goals(target, goals, binary, execute=True, lock_target_thread=True)
    protected_goals = read_goals(target)
    for tid in src_goals:
        expected = goals.get(src_files[tid][0][0].resolve())
        if isinstance(expected, GoalClear):
            continue
        saved = protected_goals.get(tid)
        if not expected or not saved or goal_revision(saved[0]) < goal_revision(expected[0]):
            raise ValueError(f"主 Home 的 Goal 校验失败：{tid}")
    print(f"已保护分页历史和 Goal，Goal 更新 {count} 条")
    return 0


def cmd_sync_goal(args: argparse.Namespace) -> int:
    target = args.codex_home
    homes = related_homes(target)
    for home in homes:
        check_local_databases(home)
    if args.clear_shared:
        thread_id = str(uuid.UUID(args.thread_id))
        files = session_files(target).get(thread_id, [])
        stamp = goal_clear_time(target, thread_id)
        if len(files) != 1 or stamp < 0:
            raise ValueError(f"找不到已确认的 Goal 清除记录：{thread_id}")
        clears = {files[0][0].resolve(): GoalClear(stamp)}
        count, failed = 0, False
        for home in homes:
            try:
                count += sync_goals(home, clears, None, execute=True, lock_target_thread=True)
            except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
                failed = True
                print(f"Goal 清除待同步：{home} · {exc}", file=sys.stderr)
        if count:
            print(f"已清除旧 Goal：{count} 条")
        return 2 if failed else 0
    goals = collect_goals(homes, args.thread_id)
    count = sync_goals(target, goals, resolve_codex_bin(args.codex_bin, target),
                       execute=True, activate=args.resume_after_limit, lock_target_thread=True)
    if count:
        print(f"已同步 Goal：{count} 条")
    return 0


def cmd_align_homes(args: argparse.Namespace) -> int:
    known = managed_session_homes()
    homes = known if args.align_all else [args.codex_home]
    if not homes:
        raise ValueError("没有找到 Codex Home")
    peers = homes if args.align_all else related_homes(args.codex_home)
    if args.execute:
        require_idle_homes(peers)
        for home in homes:
            check_local_databases(home)
    catalogs = session_catalogs(peers)
    scoped = dict(scoped_thread_names(peers, catalogs))
    # Goal keys follow the physical file even for partly shared libraries.
    canonical = {}
    goal_files = {}
    for peer in peers:
        key = library_key(peer)
        if key not in canonical:
            canonical[key] = {
                tid: [(path.resolve(), archived) for path, archived in paths]
                for tid, paths in catalogs[peer].items()
            }
        goal_files[peer] = canonical[key]
    goals = sync_goal_catalog(peers, None, catalogs=goal_files, persist=args.execute)
    gaps = home_map(homes, lambda home: missing_session_ids(home, catalogs[home]))
    results = []
    status = 0
    for home in homes:
        per_home = argparse.Namespace(**vars(args))
        per_home.codex_home = home
        missing = gaps[home]
        catalog = catalogs[home]
        if not args.json:
            print(f"\nHome：{home}（缺失 SQLite 会话索引 {len(missing)} 条）")
        if args.execute and missing:
            binary = resolve_codex_bin(args.codex_bin, home)
            if binary is None:
                raise FileNotFoundError("找不到原生 Codex")
            rebuild_session_index(home, binary, missing)
        copied = sync_goals(home, goals, resolve_codex_bin(args.codex_bin, home) if args.execute else None,
                            execute=args.execute, catalog=goal_files[home])
        if not args.json:
            print(f"Goal {'已同步' if args.execute else '待同步'}：{copied} 条")
        if local_state_db(home) is None:
            results.append({"codex_home": str(home), "missing_indexes": len(missing), "state_db": None, "goals": copied})
            if not args.json:
                print("该 Home 尚无本地会话数据库。")
            continue
        locations = repair_rollout_locations(home, execute=args.execute, catalog=catalog)
        local, names, name_conflicts = scoped[home]
        renamed = align_thread_names(home, names, local, execute=args.execute)
        if name_conflicts and not args.json:
            print(f"保留冲突名称 {name_conflicts} 条，请在目标会话用 /rename 明确名称")
        history = conflicts = 0
        if args.with_subagent_history:
            history, conflicts = repair_spawn_history(
                home, None, resolve_codex_bin(args.codex_bin, home) if args.execute else None,
                execute=args.execute,
            )
        if not args.json:
            label = "已补齐" if args.execute else "待补齐"
            if args.with_subagent_history:
                print(f"子代理分页历史{label}：{history} 条，保留有冲突的历史 {conflicts} 条")
            print(f"会话路径与归档状态需对齐：{locations} 条")
            print(f"会话重命名{'已对齐' if args.execute else '待对齐'}：{renamed} 条")
        if args.json:
            output = io.StringIO()
            with redirect_stdout(output):
                code = cmd_align(per_home, catalog=catalog)
            result = json.loads(output.getvalue())
            result["missing_indexes"] = len(missing)
            result["goals"] = copied
            result["rollout_locations"] = locations
            result["subagent_history_repaired" if args.execute else "subagent_history_pending"] = history
            result["thread_name_conflicts"] = name_conflicts
            result["subagent_history_conflicts"] = conflicts
            result["thread_names_aligned" if args.execute else "thread_names_pending"] = renamed
            results.append(result)
        else:
            code = cmd_align(per_home, catalog=catalog)
        status = max(status, code)
    if args.json and results:
        print(json.dumps(results if args.align_all else results[0], ensure_ascii=False, indent=2))
    return status


def sync_goal_catalog(homes, catalog, *, catalogs=None, persist=True):
    path = cache_home() / "codex-sessions" / "goal-offsets-v1.json"
    try:
        previous = json.loads(path.read_bytes())
    except (OSError, ValueError):
        previous = {}
    updated = {}
    goals = collect_goals(homes, catalog=catalog, catalogs=catalogs, cache=(previous if isinstance(previous, dict) else {}, updated))
    if persist and updated != previous:
        try:
            private_directory(path.parent)
            atomic_json(path, updated)
        except OSError:
            print("Goal 索引缓存未保存，下次将重新扫描正文。", file=sys.stderr)
    return goals


def portable_index_rows(homes, catalog, needed):
    """Only trust a unique shared rollout with matching local metadata."""
    candidates = {}
    for home in homes:
        db = local_state_db(home)
        if not db or not needed:
            continue
        with closing(open_sqlite_ro(db)) as conn:
            columns = {row[1] for row in conn.execute("PRAGMA table_info(threads)")}
            if not {"id", "rollout_path", "thread_source", "source", "updated_at", "archived"} <= columns:
                continue
            for start in range(0, len(needed), 400):
                chunk = needed[start:start + 400]
                marks = ",".join("?" for _ in chunk)
                for row in conn.execute(f"SELECT * FROM threads WHERE id IN ({marks})", chunk):
                    tid = row["id"]
                    if len(catalog.get(tid, [])) != 1 or not row["rollout_path"]:
                        continue
                    path, archived = catalog[tid][0]
                    if Path(row["rollout_path"]).resolve() != path or row["archived"] != archived:
                        continue
                    if row["thread_source"] not in ("user", "guardian_review"):
                        continue
                    if "attached_thread_parent_id" in columns and row["attached_thread_parent_id"]:
                        continue
                    if tid not in candidates or row["updated_at"] > candidates[tid]["updated_at"]:
                        candidates[tid] = dict(row)
    for tid, row in list(candidates.items()):
        path = catalog[tid][0][0]
        with path.open("rb") as stream:
            try:
                meta = json.loads(stream.readline())
            except ValueError:
                del candidates[tid]
                continue
        payload = meta.get("payload") if isinstance(meta, dict) else None
        source = row["source"]
        if isinstance(source, str) and source.startswith("{"):
            try:
                source = json.loads(source)
            except ValueError:
                del candidates[tid]
                continue
        if (not isinstance(payload, dict) or meta.get("type") != "session_meta"
                or payload.get("source") != source
                or payload.get("id") != tid or payload.get("forked_from_id")
                or (row["thread_source"] == "guardian_review" and payload.get("source") != {"subagent": {"other": "guardian"}})
                or (row["thread_source"] == "user" and not isinstance(payload.get("source"), str))):
            del candidates[tid]
    return candidates


def import_missing_indexes(home, missing, candidates, catalog):
    db = local_state_db(home)
    selected = missing & candidates.keys()
    if not db or not selected:
        return 0
    with closing(sqlite3.connect(db.as_uri() + "?mode=rw", uri=True, timeout=5)) as conn, conn:
        conn.execute("PRAGMA foreign_keys=ON")
        columns = {row[1] for row in conn.execute("PRAGMA table_info(threads)")}
        for tid in selected:
            row = candidates[tid]
            fields = [key for key in SPAWN_THREAD_FIELDS if key in columns and key in row]
            values = [str(catalog[tid][0][0]) if key == "rollout_path" else row[key] for key in fields]
            try:
                conn.execute(f"INSERT INTO threads ({', '.join(fields)}) "
                             f"VALUES ({', '.join('?' for _ in fields)}) ON CONFLICT(id) DO NOTHING", values)
            except sqlite3.IntegrityError:
                continue
        return conn.total_changes


def sync_home_scope(args: argparse.Namespace) -> list[Path]:
    source = args.codex_home
    targets = []
    if args.all_homes:
        if args.targets:
            raise ValueError("--all 与指定目标 Home 二选一")
        if source != (Path.home() / ".codex").resolve():
            raise ValueError("--all 请明确指定主 Home：--codex-home ~/.codex")
        managed = Path.home() / ".multicodex"
        if managed.is_symlink():
            raise ValueError("~/.multicodex 必须是实际目录")
        if managed.is_dir():
            targets = sorted(
                path.resolve() for path in managed.iterdir()
                if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}", path.name)
                and not path.is_symlink() and path.is_dir()
            )
    for value in args.targets:
        if value == ".codex":
            path = Path.home() / value
        elif re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}", value):
            path = Path.home() / ".multicodex" / value
        else:
            path = Path(value).expanduser()
        targets.append(path.resolve())
    if not targets:
        raise ValueError("没有可同步的子 Home，请指定目标或使用 --all")
    homes = [source, *targets]
    if len(set(homes)) != len(homes) or any(not home.is_dir() for home in homes):
        raise ValueError("请指定不同且已存在的 Codex Home")
    if any(home in other.parents for home in homes for other in homes):
        raise ValueError("Codex Home 不能互相嵌套")
    return homes


def cmd_sync_homes(args: argparse.Namespace) -> int:
    source, *targets = homes = sync_home_scope(args)
    if not args.execute:
        plans = _sync_plan(source, targets)
        if args.json:
            catalogs = session_catalogs(homes)
            print(json.dumps({
                "source": str(source), "homes": [str(home) for home in homes],
                "links": [{"entry": str(entry), "root": str(root),
                           "preserve_directory": entry.is_dir() and any(entry.iterdir()),
                           "files": [str(rel) for rel in sorted(additions)]}
                          for entry, root, additions in plans],
                "with_subagent_history": args.with_subagent_history,
                "missing_indexes": {str(home): len(ids) for home, ids in
                                    home_map(homes, lambda home: missing_session_ids(home, catalogs[home])).items()},
            }, ensure_ascii=False))
            return 0
        print(f"预览：共享源 {source}")
        for entry, root, additions in plans:
            print(f"  {entry} → {root}（合入 {len(additions)} 个文件）")
        print("执行时将为每个 Home 更新本地索引、会话名称和 Goal。"
              "子代理分页历史按会话恢复，或通过 --with-subagent-history 全量补齐。使用 -e 执行。")
        return 0

    if os.environ.get("CODEX_SQLITE_HOME"):
        raise ValueError("请取消 CODEX_SQLITE_HOME 覆盖，以便各 Home 使用自己的数据库")
    for home in homes:
        config = home / "config.toml"
        if config.exists() and "sqlite_home" in tomllib.loads(config.read_text(encoding="utf-8")):
            raise ValueError(f"请先取消 sqlite_home 覆盖：{config}")
        for path in home.glob("*.sqlite*"):
            info = path.lstat()
            if not stat_mode.S_ISREG(info.st_mode) or info.st_nlink > 1:
                raise ValueError(f"数据库须为独立的本地文件：{path}")
    binary = resolve_codex_bin(args.codex_bin, source)
    if binary is None:
        raise FileNotFoundError("找不到原生 Codex")
    require_idle_homes(list(dict.fromkeys(peer for home in homes for peer in related_homes(home))))
    plans = _sync_plan(source, targets)
    backups = _install_session_links(plans)
    if not args.json:
        for backup in backups:
            print(f"原目录已保留：{backup}")
    known = set(registered_homes())
    managed = Path.home() / ".multicodex"
    custom = {home for home in homes if home != (Path.home() / ".codex").resolve()
              and home.parent != managed}
    if custom - known:
        atomic_json(linked_home_registry(), sorted(str(home) for home in known | custom))
    indexes, authoritative = collect_thread_names(homes)
    catalog = session_files(source)
    unresolved = (set().union(*indexes.values()) & catalog.keys()) - authoritative.keys()
    if unresolved and not args.json:
        print(f"保留未决会话名称 {len(unresolved)} 条，未按时间覆盖。")
    if not args.json:
        print(f"检查 {len(homes)} 个 Home，共享会话 {len(catalog)} 条，正在核对 Goal…", flush=True)
    goals = sync_goal_catalog(homes, catalog)
    # Large SQLite result sets contend on Python row conversion. Parallelize
    # independent import transactions, not iteration over every existing row.
    missing = {home: missing_session_ids(home, catalog) for home in homes}
    needed = sorted(set().union(*missing.values()))
    candidates = portable_index_rows(homes, catalog, needed) if needed else {}

    def import_local(home):
        added = import_missing_indexes(home, missing[home], candidates, catalog)
        return added, missing_session_ids(home, missing[home]) if added else missing[home]

    imports = home_map((home for home in homes if missing[home]), import_local)
    for index, home in enumerate(homes, 1):
        added, remaining = imports.get(home, (0, set()))
        if not args.json:
            print(f"[{index}/{len(homes)}] {home.name} · 补入 {added} 条，原生补建 {len(remaining)} 条", flush=True)
        rebuild_session_index(home, binary, remaining)
        repair_rollout_locations(home, execute=True, catalog=catalog)
    names_updated = home_map(homes if authoritative else [], lambda home: align_thread_names(
        home, authoritative, indexes[home], execute=True,
    ))
    goal_entries = {tid: paths for tid, paths in catalog.items()
                    if len(paths) == 1 and paths[0][0] in goals}
    synced = []
    for home in homes:
        renamed = names_updated.get(home, 0)
        copied = sync_goals(home, goals, binary, execute=True, catalog=goal_entries)
        if not args.json:
            print(f"已更新本地索引：{home}（会话名称 {renamed} 条，Goal {copied} 条）")
        history, conflicts = 0, 0
        if args.with_subagent_history:
            history, conflicts = repair_spawn_history(home, None, binary, execute=True)
            if not args.json:
                print(f"子代理分页历史 {history} 条，保留有冲突的历史 {conflicts} 条")
        synced.append({"codex_home": str(home), "names": renamed, "goals": copied,
                       "history": history, "conflicts": conflicts})
    if args.json:
        print(json.dumps({"homes": synced, "unresolved_names": len(unresolved), "retained": [str(path) for path in backups]},
                         ensure_ascii=False))
    return 0


def build_parser() -> argparse.ArgumentParser:

    parser = argparse.ArgumentParser(
        prog="codex-sessions",
        description="Codex 多 Home 会话管理（清理默认只预览，-e 执行）。",
    )
    parser.add_argument(
        "--codex-home",
        type=Path,
        default=None,
        help="目标 Home；align 默认全部，其余优先读取 CODEX_HOME 和 codex-auto 当前选择",
    )
    parser.add_argument(
        "--codex-bin",
        type=Path,
        default=None,
        help="官方 Codex 可执行文件路径，默认读取 $CODEX_APP_SERVER_EXECUTABLE",
    )

    sub = parser.add_subparsers(dest="command")
    from types import SimpleNamespace

    from codex_auto.history_cli import register
    register(sub, SimpleNamespace(**globals()))

    # list
    p_list = sub.add_parser("list", aliases=["ls"], help="按分类列出 Codex 会话与磁盘占用")
    p_list.add_argument("--all-homes", action="store_true", help="查看全部 Home，并对共享正文去重")
    p_list.add_argument("--main", action="store_true", help="展开在用主会话及其活跃 subagent 树")
    p_list.add_argument("--all", action="store_true", help="展开常规分类明细，空会话请用 --category empty")
    p_list.add_argument("--category", choices=CATEGORY_ORDER, help="仅显示某个分类")
    p_list.add_argument("--json", action="store_true", help="输出 JSON")
    p_list.set_defaults(func=cmd_list)

    # Atomic deletion subcommands (strictly separate!)
    for cmd_name, (_cat, desc) in ATOMIC_COMMANDS.items():
        p_atom = sub.add_parser(cmd_name, help=f"原子清理：仅删除 {desc}（默认预览）")
        p_atom.add_argument("-e", "--execute", action="store_true", help="执行删除（默认只预览）")
        p_atom.add_argument("--json", action="store_true", help="输出 JSON")
        if cmd_name == "prune-empty":
            p_atom.add_argument("--id", dest="empty_ids", type=lambda value: str(uuid.UUID(value)),
                                action="append", help="仅检查指定的完整线程 ID，可重复使用")
        p_atom.set_defaults(func=cmd_prune_atomic)

    # Default combined prune (all 3 atomic categories + ghosts together)
    p_prune = sub.add_parser(
        "prune",
        help="默认扫描所有 Home，清理 Review、Side Chat、归档和幽灵会话（先预览）",
    )
    p_prune.add_argument("-e", "--execute", action="store_true", help="执行删除（默认只预览）")
    p_prune.add_argument("--no-ghosts", action="store_true", help="本次跳过缺文件幽灵会话")
    p_prune.add_argument("--json", action="store_true", help="输出 JSON")
    p_prune.set_defaults(func=cmd_prune_default)

    # Delete subagents of a specific active session (supports name -> thread ID resolution)
    p_sub = sub.add_parser(
        "prune-subagents",
        help="清理关联子代理及其附属 Guardian Review（按名称、标题或线程 ID 前缀解析，保留主会话）",
    )
    p_sub.add_argument("target", nargs="?", help="主会话名称、标题片段或线程 ID 前缀")
    p_sub.add_argument("--all", dest="batch", action="store_true", help="批量扫描各主会话的子代理")
    p_sub.add_argument("-e", "--execute", action="store_true", help="执行删除（默认只预览）")
    p_sub.add_argument("--include-sidechats", action="store_true", help="同时删除挂载在该会话下的 sidechat")
    p_sub.add_argument("--json", action="store_true", help="输出 JSON")
    p_sub.set_defaults(func=cmd_prune_subagents)

    # Targeted delete
    p_del = sub.add_parser("delete", help="按名称或线程 ID 定向删除指定会话（默认保护在用主会话）")
    p_del.add_argument("targets", nargs="+", help="一个或多个会话名称 / 线程 ID / 前缀")
    p_del.add_argument("-e", "--execute", action="store_true", help="执行删除（默认只预览）")
    p_del.add_argument("--allow-main", action="store_true", help="允许删除在用主会话")
    p_del.add_argument("--with-subagents", action="store_true", help="同时删除目标的活跃 subagents")
    p_del.add_argument("--json", action="store_true", help="输出 JSON")
    p_del.set_defaults(func=cmd_delete)

    p_recover = sub.add_parser("recover-deletions", help="收尾已中断的会话删除（默认只预览）")
    p_recover.add_argument("-e", "--execute", action="store_true", help="执行已核实的索引收尾")
    p_recover.add_argument("--json", action="store_true", help="输出 JSON")
    p_recover.add_argument("--all", dest="recover_all", action="store_true", help="同时检查各受管及登记 Home")
    p_recover.set_defaults(func=cmd_recover_deletions)

    p_spawn = sub.add_parser("repair-spawn-index", help="补齐本地子代理会话、父子关系及分页历史")
    p_spawn.add_argument("thread_id", nargs="?", help="只处理这一主会话的子代理树")
    p_spawn.add_argument("--all", dest="all_homes", action="store_true", help="处理所有 Home")
    p_spawn.add_argument("-e", "--execute", action="store_true", help="执行修复（默认预览）")
    p_spawn.add_argument("--json", action="store_true", help="输出 JSON")
    p_spawn.set_defaults(func=cmd_repair_spawn_index)

    p_preserve = sub.add_parser("preserve-home", help="删除子 Home 前保护共享会话历史和 Goal")
    p_preserve.set_defaults(func=cmd_preserve_home, execute=True)

    p_goal = sub.add_parser("sync-goal", help="同步目标 Home 中一条共享会话的 Goal")
    p_goal.add_argument("thread_id")
    p_goal.add_argument("--clear-shared", action="store_true", help="传播已确认的 Goal 清除")
    p_goal.add_argument("--resume-after-limit", action="store_true", help="恢复因额度暂停的 Goal")
    p_goal.set_defaults(func=cmd_sync_goal, execute=True)

    p_quick_sync = sub.add_parser(
        "sync", allow_abbrev=False, help="将所有子 Home 的会话合入 ~/.codex（默认只预览）",
    )
    sync_mode = p_quick_sync.add_mutually_exclusive_group()
    sync_mode.add_argument("-e", "--execute", action="store_true", help="执行合并与链接")
    sync_mode.add_argument("--dry-run", action="store_true", help="只预览合并与链接（默认）")
    p_quick_sync.add_argument("--with-subagent-history", action="store_true", help="同时补齐全部子代理分页历史")
    p_quick_sync.add_argument("--json", action="store_true", help="输出 JSON")
    p_quick_sync.set_defaults(func=cmd_sync_homes, targets=(), all_homes=True)

    p_sync = sub.add_parser("sync-homes", help="共享会话目录并更新各 Home 的本地索引")
    p_sync.add_argument("targets", nargs="*", help="目标 Home 名称或路径，源由 --codex-home 指定")
    p_sync.add_argument("--all", dest="all_homes", action="store_true", help="将 ~/.multicodex 下所有子 Home 合入 ~/.codex")
    p_sync.add_argument("-e", "--execute", action="store_true", help="执行同步（默认只预览）")
    p_sync.add_argument("--with-subagent-history", action="store_true", help="同时补齐全部子代理分页历史")
    p_sync.add_argument("--json", action="store_true", help="输出 JSON")
    p_sync.set_defaults(func=cmd_sync_homes)

    # SQLite VACUUM
    p_vac = sub.add_parser("vacuum", help="退出所有 Codex 后压缩 state_*.sqlite 和 thread_history_*.sqlite")
    p_vac.add_argument("--all-homes", action="store_true", help="逐一压缩所有 Home 的本地数据库")
    p_vac.add_argument("-e", "--execute", action="store_true", help="执行 VACUUM（默认只预览）")
    p_vac.add_argument("--json", action="store_true", help="输出 JSON")
    p_vac.set_defaults(func=cmd_vacuum)

    # Visibility alignment
    p_align = sub.add_parser(
        "align",
        aliases=["fix-visibility"],
        help="补齐本地会话索引并对齐可见性；默认处理主 Home 和所有子 Home，先预览",
    )
    p_align.add_argument("-e", "--execute", action="store_true", help="执行可见性对齐修复（默认只预览）")
    p_align.add_argument(
        "--provider",
        default=None,
        help="指定目标 model_provider（默认读取 config.toml，未配置则为 openai）",
    )
    p_align.add_argument(
        "--active-only",
        action="store_true",
        help="仅处理未归档的活跃会话（默认同时对齐活跃与归档会话）",
    )
    p_align.add_argument(
        "--keep-account",
        action="store_true",
        help="仅对齐 model_provider，不清除 creator_account_id / creator_user_id",
    )
    p_align.add_argument(
        "--no-index",
        action="store_true",
        help="跳过 session_index.jsonl 异常行检查与清理",
    )
    p_align.add_argument("--json", action="store_true", help="输出 JSON")
    p_align.add_argument("--with-subagent-history", action="store_true", help="同时补齐全部子代理分页历史")
    p_align.set_defaults(func=cmd_align_homes)

    return parser


def selected_codex_home() -> Path:
    from codex_auto.cli import load_settings
    from codex_auto.homes import active_home

    return active_home(load_settings())


@contextmanager
def history_changes():
    from .sessions_guards import quota_exclusion

    with session_changes(), quota_exclusion():
        yield


@contextmanager
def session_changes(*, preview: bool = False, wait: float = 0):
    directory = linked_home_registry().parent
    path = directory / "mutation.lock"
    if not preview:
        private_directory(directory)
    try:
        handle = path.open("rb" if preview else "ab")
    except FileNotFoundError:
        if not preview:
            raise
        yield
        return
    with handle:
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError as exc:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise MaintenanceBusy("已有 codex-sessions 写入操作正在运行") from exc
                time.sleep(min(0.1, remaining))
        yield


def parse_command(argv: list[str] | None = None) -> argparse.Namespace:
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "history_command", False):
        args.history_selected = args.codex_home is not None
        if not args.history_selected:
            args.codex_home = Path.home() / ".codex"
    if not args.command:
        args.command = "list"
        args.main = False
        args.all = False
        args.all_homes = False
        args.category = None
        args.json = False
        args.func = cmd_list

    if args.func is cmd_list and args.category == "empty" and (args.main or args.all):
        parser.error("--category empty 需单独查看，不能与 --main 或 --all 同用")
    if args.func is cmd_prune_subagents and bool(args.target) == args.batch:
        parser.error("prune-subagents 需要指定一个主会话或 --all")
    args.all_libraries = args.func is cmd_prune_subagents and args.batch and args.codex_home is None
    args.align_all = args.func is cmd_align_homes and args.codex_home is None
    args.prune_all = args.func in {cmd_prune_atomic, cmd_prune_default} and args.codex_home is None
    if args.command == "sync":
        args.codex_home = Path.home() / ".codex"
    if args.codex_home is None:
        args.codex_home = (
            Path.home() / ".codex" if args.func is cmd_align_homes
            else selected_codex_home()
        )
    args.codex_home = args.codex_home.expanduser().resolve()
    return args


def cmd_recover_deletions(args: argparse.Namespace) -> int:
    return sessions_delete_recovery.command(args)


def run_command(args: argparse.Namespace) -> int:
    if getattr(args, "execute", False) and args.func in {
        cmd_prune_atomic, cmd_prune_default, cmd_prune_subagents, cmd_delete,
    }:
        scopes = prune_scopes(args.codex_home) if args.prune_all or args.all_libraries else [args.codex_home]
        sessions_delete_journal.require_no_pending(
            sorted({home for scope in [args.codex_home, *scopes] for home in related_homes(scope)})
        )
    return run_prune_all(args) if args.prune_all else args.func(args)


def main(argv: list[str] | None = None) -> int:
    try:
        args = parse_command(argv)
        # Collect history statistics and check large images outside the global
        # mutation lock. Each actual write revalidates under its own locks.
        if getattr(args, "history_command", False) or args.func is cmd_vacuum:
            return args.func(args)
        if getattr(args, "execute", False):
            from .sessions_guards import quota_exclusion

            with ExitStack() as stack:
                priority = args.func is cmd_sync_goal or (
                    args.func is cmd_repair_spawn_index and args.thread_id
                )
                wait = 30 if priority else 0
                if os.getenv("CODEXDECK_RESUME_TOOL") == "1":
                    wait = 25
                stack.enter_context(session_changes(wait=wait))
                # A scoped handoff holds the target thread writer lock. It must
                # remain available while an unrelated Home verifies a reset.
                scoped_repair = (
                    args.func is cmd_repair_spawn_index and args.thread_id and not args.all_homes
                )
                if not scoped_repair and args.func not in {cmd_preserve_home, cmd_sync_goal}:
                    stack.enter_context(quota_exclusion())
                return run_command(args)
        return run_command(args)
    except MaintenanceBusy as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return os.EX_TEMPFAIL if os.getenv("CODEXDECK_RESUME_TOOL") == "1" else 2
    except (ValueError, LookupError, OSError, RuntimeError, sqlite3.Error, subprocess.TimeoutExpired) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("已中断。", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
