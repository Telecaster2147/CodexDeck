import json
import sqlite3
from contextlib import closing

import pytest
from test_sessions import MAIN, library

from codex_auto import runner
from codex_auto.quota_events import QuotaFailure
from codexdeck_management import sessions as s
from codexdeck_management import thread_names as names


@pytest.fixture
def peers(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    root, target, other = library(tmp_path, 3)
    (target / "sessions").symlink_to(root / "sessions")
    (other / "sessions").mkdir()
    original = next((root / "sessions").glob(f"*{MAIN}*"))
    (other / "sessions" / original.name).write_bytes(original.read_bytes())
    for h in (target, other):
        with closing(sqlite3.connect(h / "state_5.sqlite")) as db, db:
            db.execute("INSERT INTO threads(id, rollout_path) VALUES(?,?)",
                       (MAIN, str((h / "sessions" / original.name).resolve())))
    return root, target, other


def put(home, title, day):
    with (home / "session_index.jsonl").open("a") as stream:
        stream.write(json.dumps(dict(id=MAIN, thread_name=title,
                                     updated_at=f"2026-02-{day:02}T11:11:11Z")) + "\n")


def read(home):
    with closing(sqlite3.connect(home / "state_5.sqlite")) as db:
        return db.execute("SELECT name FROM threads WHERE id=?", (MAIN,)).fetchone()[0]


def test_later_initial_title_cannot_replace_alias(peers):
    root, target, other = peers
    put(target, "Generated continuation", 5)
    put(other, "Independent", 8)
    assert MAIN not in s.collect_thread_names([root, target])[1]
    scoped = dict(s.scoped_thread_names(peers, s.session_catalogs(peers)))
    assert scoped[root][2] == scoped[target][2] == 1
    assert MAIN not in scoped[root][1]
    assert scoped[other][1][MAIN]["thread_name"] == "Independent"
    names.prepare(root, MAIN)
    assert s.read_thread_names(root)[MAIN]["thread_name"] == "demo"
    assert read(root) is None


@pytest.mark.parametrize("strict", [True, False])
def test_manual_and_automatic_resume_seed_only_the_shared_title(peers, monkeypatch, strict):
    root, target, other = peers
    put(other, "unrelated", 7)
    monkeypatch.setattr(runner, "sync_project_trust", lambda _: None)
    monkeypatch.setattr(runner, "_ensure_resume", lambda *args: True)
    monkeypatch.setattr(runner, "_sync_resume_goal", lambda *args: True)
    assert runner._prepare_resume("mock", target, QuotaFailure(MAIN, root, None), strict=strict)
    assert read(target) == "demo" and read(other) is None
    names.prepare(target, MAIN)
    assert len(names.history(target)[MAIN]) == 1
    put(target, "new label", 9)
    with closing(sqlite3.connect(target / "state_5.sqlite")) as db, db:
        db.execute("UPDATE threads SET name='new label' WHERE id=?", (MAIN,))
    names.prepare(root, MAIN)
    assert read(root) == "new label"
    put(root, "third label", 10)
    names.prepare(target, MAIN)
    assert read(target) == "third label"


def test_conflicting_edits_are_not_resolved_by_clock(peers):
    root, target, _ = peers
    names.prepare(target, MAIN)
    put(root, "one", 8)
    put(target, "two", 9)
    assert MAIN not in s.collect_thread_names([root, target])[1]


def test_changed_index_rejected_and_new_home_seeded_before_sqlite(peers):
    root, target, _ = peers
    entry = s.read_thread_names(root)[MAIN]
    names.update_one(target, None, entry, None)
    assert s.read_thread_names(target)[MAIN] == entry
    put(target, "manual", 12)
    with pytest.raises(ValueError, match="其他窗口"):
        names.update_one(target, s.local_state_db(target), entry, None)
    assert read(target) is None


def test_symlink_and_duplicate_rollouts_do_not_leak_names(peers):
    root, target, other = peers
    (target / "session_index.jsonl").symlink_to(other / "session_index.jsonl")
    with pytest.raises(OSError):
        names.prepare(target, MAIN)
    assert not (other / "session_index.jsonl").exists()
    (root / "sessions" / f"rollout-other-{MAIN}.jsonl").touch()
    names.prepare(target, MAIN)
    assert read(target) is None


def test_incremental_batch_stops_on_external_rename(peers):
    root, target, _ = peers
    checkpoint = names.AppendCheckpoint(target, {})
    entry = names.history(root)[MAIN][-1]
    names.append_name(target, entry, None, checkpoint=checkpoint)
    put(target, "concurrent edit", 24)
    with pytest.raises(ValueError, match="索引已变化"):
        names.append_name(target, {**entry, "id": "next"}, None, checkpoint=checkpoint)
    assert names.history(target)[MAIN][-1]["thread_name"] == "concurrent edit"
