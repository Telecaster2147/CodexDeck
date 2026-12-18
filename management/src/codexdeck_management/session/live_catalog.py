"""Detect shared session changes without opening every rollout on every launch."""

from __future__ import annotations

import hashlib
import os
import re
import stat
from contextlib import closing
from pathlib import Path

from .catalog import library_key
from .delete_journal import require_no_pending
from .guards import digest
from .scope import check_local_databases, managed_session_homes
from .store import local_state_db, open_sqlite_ro

_ROLLOUT = re.compile(r"rollout-(?:.*-)?([a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12})\.jsonl$")
_FIELDS = ("id", "rollout_path", "updated_at", "updated_at_ms", "archived", "archived_at",
           "name", "title", "preview", "recency_at", "recency_at_ms", "thread_source")


def shared_homes(home: Path) -> list[Path]:
    primary = Path.home() / ".codex"
    root = Path.home() / ".multicodex"
    if home != primary and home.parent != root:
        return []
    if home.is_symlink() or not home.is_dir():
        return []
    roots = library_key(home)
    if roots[0] == roots[1] or not all(p.is_dir() for p in roots):
        return []
    peers = [h for h in managed_session_homes() if (h == primary or h.parent == root)
             and not h.is_symlink() and library_key(h) == roots]
    if home not in peers or len(peers) < 2:
        return []
    require_no_pending(peers)
    for peer in peers:
        check_local_databases(peer)
    return peers


def _stamp(path):
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def revision(peers, directories):
    # Directory timestamps catch moves even before the native DB commit.
    markers = []
    for home in peers:
        db = local_state_db(home)
        markers.append((home, db, _stamp(home / "session_index.jsonl"),
                        _stamp(home / "config.toml"),
                        db and _stamp(db), db and _stamp(Path(str(db) + "-wal"))))
    for path in directories:
        markers.append((path, _stamp(path)))
    return digest(markers)


def watched_directories(home, previous):
    roots = library_key(home)
    directories = list(roots)
    for root, relative in previous.get("directories", []):
        if type(root) is not int or not isinstance(relative, str):
            raise ValueError("invalid checkpoint")
        part = Path(relative)
        if part.is_absolute() or ".." in part.parts or root not in (0, 1):
            raise ValueError("invalid checkpoint")
        directories.append(roots[root] / part)
    return directories


def subdirectories(home, directories):
    return sorted((index, str(path.relative_to(root)))
                  for index, root in enumerate(library_key(home))
                  for path in directories if path != root and path.is_relative_to(root))


def _raise(error):
    raise error


def inventory(home, ids=None):
    directories = []
    files = {}
    stamps = {}
    for root, archived in zip(library_key(home), (False, True), strict=True):
        for folder, _, names in os.walk(root, onerror=_raise):
            directories.append(Path(folder))
            for name in names:
                if not (match := _ROLLOUT.fullmatch(name)):
                    continue
                if ids is not None and match[1] not in ids:
                    continue
                path = Path(folder) / name
                info = path.lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError("unsafe rollout")
                tid = match[1]
                files.setdefault(tid, []).append((path, archived))
                stamps[tid] = (str(path), info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
    return files, stamps, directories


def fingerprints(peers, stamps, histories):
    """Cache only hashes of metadata. Never persist names, paths, or text."""
    hashes = {tid: hashlib.sha256(repr(stamp).encode()) for tid, stamp in stamps.items()}
    for home in peers:
        db = local_state_db(home)
        if not db:
            continue
        with closing(open_sqlite_ro(db)) as conn:
            columns = {r[1] for r in conn.execute("PRAGMA table_info(threads)")}
            fields = [key for key in _FIELDS if key in columns]
            if "id" not in fields:
                raise ValueError("missing threads index")
            for row in conn.execute(f"SELECT {','.join(fields)} FROM threads"):
                if row[0] in hashes:
                    hashes[row[0]].update(repr((home, tuple(row))).encode())
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                            "AND name='thread_spawn_edges'").fetchone():
                for parent, child in conn.execute(
                    "SELECT parent_thread_id,child_thread_id FROM thread_spawn_edges"
                ):
                    if child in hashes:
                        hashes[child].update(repr((home, parent)).encode())
        for tid, rows in histories[home].items():
            if tid in hashes:
                hashes[tid].update(repr((home, rows)).encode())
    return {tid: h.hexdigest() for tid, h in hashes.items()}
