"""Run existing preview algorithms without applying their mutation plans."""

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import codexdeck

from codex_auto import history_plan, history_space, space
from codex_auto.homes import DEFAULT_HOME

from . import sessions

_FAILURES = (OSError, ValueError, RuntimeError, sqlite3.Error, LookupError, TypeError)


def _snapshot(path):
    # A normal read-only SQLite connection can create WAL sidecars on an idle DB.
    wal = path.with_name(path.name + "-wal")
    shm = path.with_name(path.name + "-shm")
    if path.with_name(path.name + "-journal").exists():
        raise ValueError
    if wal.exists() and wal.stat().st_size:
        if not shm.exists():
            raise ValueError
        return sessions.open_sqlite_ro(path)
    db = sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True, timeout=0)
    db.row_factory = sqlite3.Row
    return db


def _history(paths):
    for home in paths:
        for folder in ("sessions", "archived_sessions"):
            root = home / folder
            if root.is_symlink():
                main = Path.home() / DEFAULT_HOME / folder
                if main.resolve() != main or root.resolve(strict=True) != main:
                    raise ValueError
    api = SimpleNamespace(**vars(sessions))
    api.open_sqlite_ro = _snapshot
    api.read_goals = lambda home: sessions.read_goals(home, opener=_snapshot)
    records, _ = history_space.inventory(api, paths)
    plans, _ = history_plan.plan(api, paths, records)
    return sum(item[0].size for item in plans)


def _collect(homes, categories):
    dedup = history = 0
    if any(categories[k] for k in ("installs", "plugins", "plugin_tree")):
        try:
            main = Path.home() / DEFAULT_HOME
            if main.is_symlink():
                raise ValueError
            info = space.inspect_installs()
            dedup = None if info["blockers"] else info["estimated_reclaim"]
        except _FAILURES:
            dedup = None
    if categories["history"]:
        try:
            history = _history(list(homes.values()))
        except _FAILURES:
            history = None
    return dedup, history


def estimates(homes, categories, stop):
    """Allow the panel to stop even during a large read-only hash or history scan."""
    if stop is None:
        return _collect(homes, categories)
    if stop.is_set():
        raise InterruptedError
    if not any(categories[k] for k in ("installs", "plugins", "plugin_tree", "history")):
        return 0, 0
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(str(p) for p in (
        Path(__file__).resolve().parents[1], Path(codexdeck.__file__).resolve().parents[1],
    )))
    with subprocess.Popen(
        [sys.executable, "-P", "-m", __name__], env=env, stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
    ) as proc:
        try:
            payload = json.dumps([list(homes), categories])
            while not stop.is_set():
                try:
                    text, _ = proc.communicate(payload, timeout=0.15)
                except subprocess.TimeoutExpired:
                    payload = None
                    continue
                if proc.returncode:
                    return None, None
                return tuple(json.loads(text))
            raise InterruptedError
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


if __name__ == "__main__":
    from .storage_report import managed

    names, categories = json.load(sys.stdin)
    homes = managed()
    if list(homes) != names:
        raise SystemExit(2)
    print(json.dumps(_collect(homes, categories)))
