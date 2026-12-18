"""Incremental, additive updates to independent native session indexes."""

from __future__ import annotations

import sqlite3
import stat
from contextlib import closing
from pathlib import Path

from .catalog import library_key
from .guards import identity
from .live_evidence import _header, _location, _matches, _snapshot, _source, _stamp, _updates
from .scope import SHARED_SESSION_DIRS, check_local_databases, lock_thread_writer
from .spawn import SPAWN_THREAD_FIELDS
from .store import local_state_db
from .visibility import detect_target_provider

_INSERT_FIELDS = set(SPAWN_THREAD_FIELDS) - {
    "model_provider", "sandbox_policy", "approval_mode", "name", "git_origin_url",
}


def _apply(conn, target, roots, db, db_id, tid, path, archived, header, payload,
           donor, candidate, edge_donor, donor_edge, columns, current, edge):
    local = target / SHARED_SESSION_DIRS[int(archived)] / path.relative_to(roots[int(archived)])
    if current is not None and (not _location(current, path, archived, roots)
                                or _source(current.get("source")) != payload["source"]):
        raise ValueError("conflicting target pointer")
    parent = header.spawn_parent
    if edge is not None and edge[0] != parent:
        raise ValueError("conflicting spawn parent")
    if parent and (not isinstance(parent, str) or parent == tid):
        raise ValueError("invalid spawn parent")
    if parent and not edge and (not donor_edge or donor_edge[0] != parent):
        raise ValueError("unverified spawn relation")
    if current is None:
        values = {k: candidate[k] for k in _INSERT_FIELDS & columns & candidate.keys()}
        values.update(rollout_path=str(local), archived=int(archived))
        if "archived_at" in columns and not archived:
            values["archived_at"] = None
        if "model_provider" in columns:
            values["model_provider"] = detect_target_provider(target)[0]
        if "sandbox_policy" in columns:
            values["sandbox_policy"] = '{"type":"read-only"}'
        if "approval_mode" in columns:
            values["approval_mode"] = "on-request"
        for key, ref in (("forked_from_id", header.fork),
                         ("attached_thread_parent_id", payload.get("attached_thread_parent_id"))):
            if key in columns and ref and candidate.get(key) == ref:
                values[key] = ref
    else:
        values = _updates(current, candidate, local, archived, columns)
        if current["rollout_path"] == str(path) or Path(current["rollout_path"]).resolve() == path:
            values.pop("rollout_path", None)
    if not values and (not parent or edge):
        return False
    with lock_thread_writer(target, tid):
        check_local_databases(target)
        if (library_key(target) != roots or local_state_db(target) != db
                or identity(db, version=False) != db_id):
            raise ValueError("target database changed")
        if library_key(donor) != roots or _snapshot(donor, {tid})[0].get(tid) != candidate:
            raise ValueError("donor row changed")
        if parent and not edge:
            if (library_key(edge_donor) != roots
                    or _snapshot(edge_donor, {tid})[1].get(tid) != donor_edge):
                raise ValueError("donor edge changed")
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute("SELECT * FROM threads WHERE id=?", (tid,)).fetchone()
            if (dict(row) if row else None) != current:
                raise ValueError("target row changed")
            if parent:
                actual_edge = conn.execute(
                    "SELECT parent_thread_id,status FROM thread_spawn_edges WHERE child_thread_id=?",
                    (tid,),
                ).fetchone()
                if (tuple(actual_edge) if actual_edge else None) != edge:
                    raise ValueError("target edge changed")
            if current is None:
                keys = sorted(values)
                conn.execute(f"INSERT INTO threads ({','.join(keys)}) VALUES "
                             f"({','.join('?' for _ in keys)})", [values[k] for k in keys])
            elif values:
                conn.execute(f"UPDATE threads SET {','.join(k + '=?' for k in values)} WHERE id=?",
                             [*values.values(), tid])
            if parent and not edge:
                if not conn.execute("SELECT 1 FROM threads WHERE id=?", (parent,)).fetchone():
                    raise ValueError("parent index pending")
                conn.execute("INSERT INTO thread_spawn_edges(parent_thread_id,child_thread_id,status)"
                             " VALUES(?,?,?)", (parent, tid, donor_edge[1]))
            after, _ = _header(path, roots, archived, tid)
            if (library_key(target) != roots or local_state_db(target) != db
                    or identity(db, version=False) != db_id
                    or after.signature != header.signature
                    or not stat.S_ISREG(after.info.st_mode)
                    or (after.info.st_dev, after.info.st_ino) != (header.info.st_dev, header.info.st_ino)
                    or after.info.st_size < header.info.st_size
                    or local.resolve() != path):
                raise ValueError("rollout changed")
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
    return True


def reconcile(target: Path, peers: list[Path], files: dict[str, list[tuple[Path, bool]]],
              ids: set[str], *, snapshots=None) -> tuple[int, set[str]]:
    """Update verified native rows under the caller's session_changes lock."""
    if not ids:
        return 0, set()
    roots = library_key(target)
    try:
        check_local_databases(target)
        db = local_state_db(target)
        if db is None or len(set(roots)) != 2:
            return 0, set(ids)
        db_id = identity(db, version=False)
        if snapshots is None:
            snapshots = [(peer, *_snapshot(peer, ids)) for peer in dict.fromkeys(peers)
                         if library_key(peer) == roots]
        current_rows, current_edges = next(((rows, edges) for peer, rows, edges in snapshots
                                            if peer == target), (None, None))
        if current_rows is None:
            current_rows, current_edges = _snapshot(target, ids)
        conn = sqlite3.connect(db.as_uri() + "?mode=rw", uri=True, timeout=.1)
    except (OSError, ValueError, RuntimeError, sqlite3.Error):
        return 0, set(ids)
    count, retry = 0, set()
    with closing(conn):
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        columns = {col[1] for col in conn.execute("PRAGMA table_info(threads)")}
        children = {child for _, _, relations in snapshots for child in relations}
        for tid in sorted(ids, key=lambda key: (key in children, key)):
            try:
                [(path, archived)] = files.get(tid, [])
                header, payload = _header(path, roots, archived, tid)
                candidates = [(peer, rows[tid], edges.get(tid)) for peer, rows, edges in snapshots
                              if tid in rows and _matches(rows[tid], path, archived, payload["source"])]
                donor, candidate, _ = max(candidates, key=lambda item: _stamp(item[1]))
                edge_donor, edge = next(((peer, e) for peer, _, e in candidates
                                         if e and e[0] == header.spawn_parent), (None, None))
                count += _apply(conn, target, roots, db, db_id, tid, path, archived, header, payload,
                                donor, candidate, edge_donor, edge, columns,
                                current_rows.get(tid), current_edges.get(tid))
            except (OSError, ValueError, RuntimeError, sqlite3.Error, KeyError, TypeError):
                retry.add(tid)
    return count, retry
