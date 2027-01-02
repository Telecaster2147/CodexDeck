"""Hide confirmed native deletions from stale list replicas without deleting local data."""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing
from uuid import UUID

from codex_auto.constants import auto_directory
from codex_auto.storage import write_auto_config

from .catalog import library_key
from .guards import digest, identity
from .live_catalog import inventory, shared_homes
from .live_pending import _writer_busy
from .store import local_state_db

_LIMIT = 512
_LIFETIME = 30 * 86400


def _path(home):
    # Windows launched before the upgrade may still write UUID-only lists.
    return auto_directory() / "session-sync" / (digest(library_key(home)) + ".deleted-v2.json")


def _read(home):
    try:
        values = json.loads(_path(home).read_bytes())
        now = time.time()
        if isinstance(values, dict) and len(values) <= _LIMIT:
            return {tid: row for tid, row in values.items()
                    if str(UUID(tid)) == tid and isinstance(row, list) and len(row) == 2
                    and isinstance(row[0], str) and type(row[1]) in (int, float)
                    and 0 <= now - row[1] < _LIFETIME}
    except (ValueError, OSError):
        pass
    # Old lists do not identify a source. They cannot prove a current deletion.
    return {}


def _save(home, records):
    recent = sorted(records, key=lambda tid: records[tid][1])[-_LIMIT:]
    write_auto_config(_path(home), {tid: records[tid] for tid in recent})


def _present(db, ids):
    if not ids:
        return set()
    # Never wait for a SQLite writer on the native response path.
    uri = db.absolute().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=0)) as conn:
        found = set()
        ordered = tuple(ids)
        for start in range(0, len(ordered), _LIMIT):
            batch = ordered[start:start + _LIMIT]
            marks = ",".join("?" for _ in batch)
            found.update(row[0] for row in conn.execute(
                f"SELECT id FROM threads WHERE id IN ({marks})", batch,
            ))
        return found


def source_key(home):
    db = local_state_db(home)
    roots = library_key(home)
    if not db or not all(root.is_dir() for root in roots):
        return None
    return digest([identity(path, version=False) for path in (home, db, *roots)])


def previous_mark(home, tid):
    """Only a new direct request with a live source row can supersede a revocation."""
    if (row := _read(home).get(tid)) and shared_homes(home):
        db = local_state_db(home)
        if db and _present(db, {tid}):
            return digest((tid, row[1]))
    return ""


def confirm(home, ids, source=None, prior=""):
    """Require an acknowledged delete, absent source row and absent shared file."""
    from ..sessions import session_changes

    source = source or source_key(home)
    with session_changes():
        if (not source or not (peers := shared_homes(home)) or not (db := local_state_db(home))
                or source_key(home) != source):
            return set()
        records = _read(home)
        files, _, _ = inventory(home, ids)
        # Repeated notifications must not extend or re-arm an old deletion.
        if ids & records.keys():
            recheck(home, peers, files, ids)
            records = _read(home)
        remaining = {tid for tid in ids if tid not in records
                     or (prior and prior == digest((tid, records[tid][1])))}
        removed = remaining - files.keys() - _present(db, remaining)
        removed = {tid for tid in removed if not any(_writer_busy(peer, tid) for peer in peers)}
        if source_key(home) != source:
            return set()
        if removed:
            records.update({tid: [source, time.time()] for tid in removed})
            _save(home, records)
        return remaining - removed


def recheck(home, peers, files, ids=None):
    """Revoke obsolete marks under the session lock, including on ordinary sync."""
    records = _read(home)
    active = {tid for tid, row in records.items() if row[0] and (ids is None or tid in ids)}
    if not active:
        return set()
    sources = {source_key(peer): peer for peer in peers}
    hidden = set()
    uncertain = set()
    for key in {records[tid][0] for tid in active}:
        if (peer := sources.get(key)) and (db := local_state_db(peer)):
            missing = {tid for tid in active if tid not in files and records[tid][0] == key}
            try:
                absent = missing - _present(db, missing)
            except sqlite3.Error:
                uncertain.update(missing)
                continue
            if key == source_key(peer):
                hidden.update(absent)
    if obsolete := active - hidden - uncertain:
        for tid in obsolete:
            records[tid][0] = ""
        _save(home, records)
    return hidden


def hidden(home, ids=None):
    from ..sessions import session_changes

    if not any(row[0] and (ids is None or tid in ids) for tid, row in _read(home).items()):
        return set()
    with session_changes():
        if not (peers := shared_homes(home)):
            return set()
        files, _, _ = inventory(home, ids)
        removed = recheck(home, peers, files, ids)
        return {tid for tid in removed if not any(_writer_busy(peer, tid) for peer in peers)}
