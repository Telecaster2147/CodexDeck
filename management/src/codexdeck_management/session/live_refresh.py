"""Reconcile one selected Home or fan out a batch of verified native events."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from codex_auto.constants import auto_directory
from codex_auto.storage import write_auto_config

from .. import thread_names
from .catalog import library_key
from .guards import digest
from .live_catalog import (
    fingerprints,
    inventory,
    revision,
    shared_homes,
    subdirectories,
    watched_directories,
)
from .live_deleted import recheck
from .live_evidence import _snapshot
from .live_index import reconcile
from .live_pending import Receipts, unreferenced
from .rollouts import read_rollout_header
from .scope import check_local_databases, lock_thread_writer
from .store import local_state_db, open_sqlite_ro


def _read(path):
    try:
        data = json.loads(path.read_bytes())
        if isinstance(data, dict) and isinstance(data.get("records"), dict):
            return data
    except (ValueError, OSError):
        pass
    return {}


def _names(home, files, ids, histories, winners):
    pending, conflicts = set(), set()
    db = local_state_db(home)
    if not db or not ids:
        return pending, conflicts
    checkpoint = None
    with closing(open_sqlite_ro(db)) as conn:
        if "name" not in {r[1] for r in conn.execute("PRAGMA table_info(threads)")}:
            return pending, conflicts
        for tid in ids:
            if not (entry := winners.get(tid)):
                if any(tid in h for h in histories.values()):
                    conflicts.add(tid)
                continue
            previous = histories[home].get(tid, [None])[-1]
            row = conn.execute("SELECT name,rollout_path,archived FROM threads WHERE id=?", (tid,)).fetchone()
            if not row or (previous == entry and row[0] == entry["thread_name"]):
                continue
            if row[0] and row[0] != entry["thread_name"] and (
                not previous or row[0] != previous["thread_name"]
            ):
                conflicts.add(tid)
                continue
            try:
                [(path, archived)] = files[tid]
                with lock_thread_writer(home, tid):
                    check_local_databases(home)
                    if (local_state_db(home) != db or Path(row[1]).resolve() != path
                            or row[2] != int(archived) or path.resolve() != path
                            or read_rollout_header(path).thread_id != tid):
                        raise ValueError("session changed")
                    if previous != entry and checkpoint is None:
                        checkpoint = thread_names.AppendCheckpoint(home, histories[home])
                    thread_names.update_one(home, db, entry, previous, checkpoint=checkpoint)
            except (ValueError, OSError, RuntimeError, sqlite3.Error):
                pending.add(tid)
    return pending, conflicts


def synchronize(home: Path, ids=None, *, broadcast=False, force=False):
    from ..sessions import session_changes

    if not (peers := shared_homes(home)):
        return 0, 0
    with session_changes(wait=.75):
        if peers != shared_homes(home):
            raise ValueError("shared scope changed")
        directory = auto_directory()
        receipts = Receipts(directory, peers)
        outstanding = receipts.pending(home)
        key = digest([home, peers, library_key(home)])
        cache = directory / "session-sync" / (key + ".json")
        previous = _read(cache) if ids is None and not force else {}
        try:
            folders = watched_directories(home, previous)
        except (ValueError, TypeError, IndexError, KeyError):
            previous = {}
            folders = list(library_key(home))
        before = revision(peers, folders) if ids is None else None
        retries = receipts.retries() if ids is None else set()
        if (before and not outstanding and previous.get("revision") == before
                and not retries.difference(previous.get("records", {}))):
            return 0, 0

        files, stamps, directories = inventory(home, ids)
        recheck(home, peers, files, ids)
        eligible = files.keys() if ids is None else ids & files.keys()
        conflicts = {tid for tid in eligible if len(files[tid]) != 1}
        histories = {h: thread_names.history(h) for h in peers}
        winners = thread_names.resolve(histories)
        records = {}
        if ids is None:
            records = fingerprints(peers, stamps, histories)
            old = previous.get("records", {})
            eligible = {tid for tid in eligible if tid in outstanding or records[tid] != old.get(tid)}
        targets = [p for p in peers if p != home] if broadcast else [home]
        missing = set() if ids is None else ids - files.keys()
        # Still return missing IDs to the short retry loop: a native notification
        # may precede its first commit. Only persist evidence-backed retries.
        absent = (retries | missing) - files.keys()
        unused = unreferenced(peers, absent, histories) if absent else set()
        receipts.discard_retries(unused)
        pending = set(missing)
        ambiguous = set(conflicts)
        work = eligible - conflicts
        snapshots = [(h, *_snapshot(h, work)) for h in peers] if work else []
        for target in targets:
            if not local_state_db(target):
                # Only the native client may initialize its database.
                continue
            retry, disputed = set(), set()
            if work:
                _, retry = reconcile(target, peers, files, work, snapshots=snapshots)
                delayed, disputed = _names(target, files, work - retry, histories, winners)
                retry |= delayed
            receipts.result(target, files.keys(), retry | (missing - unused), ambiguous | disputed)
            pending.update(retry)
            conflicts.update(disputed)
        if ids is None:
            # Keep unresolved conflicts and delayed files visible to explicit checks.
            pending.update(receipts.pending(home) - files.keys())
            # Never acknowledge concurrent changes, even if caused by our own writes.
            for tid in pending | conflicts:
                records.pop(tid, None)
            nested = subdirectories(home, directories)
            updated = watched_directories(home, {"directories": nested})
            after = revision(peers, updated)
            write_auto_config(cache, {
                "records": records, "directories": nested,
                "revision": after if before == after and not pending and not conflicts else None,
                "conflicts": len(conflicts),
            })
        receipts.save()
        return len(pending), len(conflicts)
