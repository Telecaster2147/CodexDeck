"""Private retry receipts. Only thread IDs and hashed Home identities are retained."""

from __future__ import annotations

import json
import time
from uuid import UUID

from codex_auto.storage import write_auto_config

from .catalog import library_key
from .guards import digest


def _key(target):
    return digest([target, library_key(target)])


def _ids(items):
    if not isinstance(items, list):
        return set()
    return {item for item in items if isinstance(item, str) and str(UUID(item)) == item}


class Receipts:
    """Serialized by the Sessions mutation lock. Never trust these as write authority."""

    def __init__(self, directory, peers):
        self.path = directory / "session-sync.json"
        try:
            value = json.loads(self.path.read_bytes())
            jobs = value["jobs"]
            self.jobs = {
                key: (_ids(job[0]), _ids(job[1]))
                for home in peers if (job := jobs.get(key := _key(home)))
            }
        except (OSError, ValueError, AttributeError, TypeError, KeyError, IndexError):
            self.jobs = {}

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
