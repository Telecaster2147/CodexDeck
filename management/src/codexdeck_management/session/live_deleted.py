"""Hide confirmed native deletions from stale list replicas without deleting local data."""

from __future__ import annotations

import json
from contextlib import closing
from uuid import UUID

from codex_auto.constants import auto_directory
from codex_auto.storage import write_auto_config

from .catalog import library_key
from .guards import digest, identity
from .live_catalog import inventory, shared_homes
from .store import local_state_db, open_sqlite_ro


def _path(home):
    return auto_directory() / "session-sync" / (digest(library_key(home)) + ".deleted.json")


def _read(home):
    try:
        values = json.loads(_path(home).read_bytes())
        if isinstance(values, list):
            return {str(UUID(v)) for v in values if isinstance(v, str)}
    except (ValueError, OSError):
        pass
    return set()


def source_key(home):
    db = local_state_db(home)
    roots = library_key(home)
    if not db or not all(root.is_dir() for root in roots):
        return None
    return digest([identity(path, version=False) for path in (home, db, *roots)])


def confirm(home, ids, source=None):
    """Require an acknowledged delete, absent source row and absent shared file."""
    from ..sessions import session_changes

    source = source or source_key(home)
    with session_changes():
        if (not source or not shared_homes(home) or not (db := local_state_db(home))
                or source_key(home) != source):
            return set()
        files, _, _ = inventory(home, ids)
        with closing(open_sqlite_ro(db)) as conn:
            removed = {tid for tid in ids - files.keys()
                       if not conn.execute("SELECT 1 FROM threads WHERE id=?", (tid,)).fetchone()}
        if source_key(home) != source:
            return set()
        if removed:
            write_auto_config(_path(home), sorted(_read(home) | removed))
        return ids - removed


def hidden(home):
    """A restored file takes precedence over any previous notification."""
    if not shared_homes(home) or not (removed := _read(home)):
        return set()
    files, _, _ = inventory(home, removed)
    return removed - files.keys()
