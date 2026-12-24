"""Private retry receipts. Only thread IDs and hashed Home identities are retained."""

from __future__ import annotations

import fcntl
import json
import os
import time
from contextlib import ExitStack
from uuid import UUID

from codex_auto.storage import write_auto_config

from .catalog import library_key
from .guards import digest
from .live_evidence import _snapshot


def _key(target):
    return digest([target, library_key(target)])


def _ids(items):
    if not isinstance(items, list):
        return set()
    valid = set()
    for item in items:
        try:
            if isinstance(item, str) and str(UUID(item)) == item:
                valid.add(item)
        except ValueError:
            continue
    return valid


def _writer_busy(home, tid):
    # Probe existing locks without creating any files in a peer Home.
    folder = home / "thread-writer-locks"
    if folder.is_symlink():
        return True
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        with ExitStack() as cleanup:
            for name in (".coordination.lock", f"{tid}.lock"):
                try:
                    fd = os.open(folder / name, flags)
                except FileNotFoundError:
                    continue
                cleanup.callback(os.close, fd)
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except OSError:
        return True
    return False


def unreferenced(peers, missing, histories):
    """Identify absent notification IDs. This never authorizes a session deletion."""
    unused = set(missing)
    for home in peers:
        unused.difference_update(histories[home])
        if not unused:
            return set()
        rows, edges = _snapshot(home, unused)
        unused.difference_update(rows, edges)
    return {tid for tid in unused if not any(_writer_busy(h, tid) for h in peers)}


class Receipts:
    """Serialized by the Sessions mutation lock. Never trust these as write authority."""

    def __init__(self, directory, peers):
        self.keys = {_key(home) for home in peers}
        self.path = directory / "session-sync.json"
        try:
            value = json.loads(self.path.read_bytes())
            jobs = value["jobs"]
            self.jobs = {
                key: (_ids(job[0]), _ids(job[1]))
                for key, job in jobs.items()
                if isinstance(job, list) and len(job) == 2
                and len(key) == 64 and all(c in "0123456789abcdef" for c in key)
            }
        except (OSError, ValueError, AttributeError, TypeError, KeyError, IndexError):
            self.jobs = {}

    def retries(self):
        return set().union(*(self.jobs[key][0] for key in self.keys if key in self.jobs))

    def discard_retries(self, unused):
        for key in self.keys & self.jobs.keys():
            self.jobs[key][0].difference_update(unused)

    def pending(self, target):
        retry, conflicts = self.jobs.get(_key(target), (set(), set()))
        return retry | conflicts

    def result(self, target, ids, pending, conflicts):
        key = _key(target)
        retry, disputed = self.jobs.get(key, (set(), set()))
        if ids is None:
            retry, disputed = set(), set()
        else:
            retry -= ids
            disputed -= ids
        self.jobs[key] = (retry | pending, disputed | conflicts)

    def save(self):
        write_auto_config(self.path, {
            "updated_at": time.time(),
            "pending": sum(len(retry) for retry, _ in self.jobs.values()),
            "conflicts": sum(len(conflicts) for _, conflicts in self.jobs.values()),
            "jobs": {key: [sorted(retry), sorted(conflicts)]
                     for key, (retry, conflicts) in self.jobs.items() if retry or conflicts},
        })
