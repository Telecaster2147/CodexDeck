import json
import sqlite3
from contextlib import closing
from unittest.mock import Mock
from uuid import uuid4

import pytest

from codex_auto import handoff


@pytest.fixture
def tree(tmp_path, monkeypatch):
    old, new = tmp_path / "source", tmp_path / "target"
    (old / "sessions").mkdir(parents=True)
    new.mkdir()
    (new / "sessions").symlink_to(old / "sessions")
    parent, child, leaf = (str(uuid4()) for _ in range(3))
    for home in (old, new):
        with closing(sqlite3.connect(home / "state_5.sqlite")) as db, db:
            db.execute("CREATE TABLE threads(id,rollout_path,thread_source,history_mode,archived,updated_at)")
            db.execute("CREATE TABLE thread_spawn_edges(parent_thread_id,child_thread_id,status)")
            for ancestor, tid in ((parent, child), (child, leaf)):
                path = old / "sessions" / tid
                path.touch()
                db.execute("INSERT INTO threads VALUES(?,?,'subagent','paginated',0,100)", (tid, str(path)))
                db.execute("INSERT INTO thread_spawn_edges VALUES(?,?,'open')", (ancestor, tid))
        with closing(sqlite3.connect(home / "thread_history_1.sqlite")) as db, db:
            db.execute("CREATE TABLE thread_turns(thread_id,turn_id,status,completed_at,error_json,rollout_ordinal)")
    monkeypatch.setattr(handoff, "log_note", Mock())

    def turn(home, turn_id="first", status="failed", completed=100, quota=True, ordinal=1):
        error = json.dumps({"codexErrorInfo": "usageLimitExceeded"} if quota else {})
        with closing(sqlite3.connect(home / "thread_history_1.sqlite")) as db, db:
            db.execute("INSERT INTO thread_turns VALUES(?,?,?,?,?,?)",
                       (leaf, turn_id, status, completed, error, ordinal))

    turn(old)
    turn(new, status="inProgress")
    return old, new, parent, child, leaf, turn


def test_quiet_source_skips_repeated_scans_until_late_failure(tree, monkeypatch):
    old, new, parent, _, _, turn = tree
    children = Mock(wraps=handoff._children)
    monkeypatch.setattr(handoff, "_children", children)
    poller = handoff.Handoff(old, new, parent, lambda: True, since=101)
    assert poller.poll("current") is None
    assert poller.poll("current") is None
    assert children.call_count == 1
    turn(old, completed=102, ordinal=2)
    assert poller.poll("current") is not None
    assert poller.poll("current") is None


def test_nested_stop_and_initial_report_deduplicate_by_turn(tree):
    old, new, parent, _, leaf, turn = tree
    assert handoff.late_stops(old, new, parent, 100) == {leaf}
    repair = Mock(return_value=True)
    check = handoff.Handoff(old, new, parent, repair, since=100,
                            reported=frozenset({(leaf, "first")}))
    assert check.poll("parent-turn") is None
    repair.assert_not_called()
    turn(old, "second", ordinal=2)
    turn(new, "second", status="inProgress", ordinal=2)
    assert leaf in str(check.poll("parent-turn"))
    assert check.poll("parent-turn") is None
    repair.assert_called_once()


@pytest.mark.parametrize("mutation", ["ambiguous", "closed", "archived", "moved", "file"])
def test_nested_ownership_must_remain_unambiguous_in_both_homes(tree, mutation):
    old, new, parent, child, leaf, _ = tree
    with closing(sqlite3.connect(new / "state_5.sqlite")) as db, db:
        if mutation == "ambiguous":
            db.execute("INSERT INTO thread_spawn_edges VALUES(?,?,'closed')", (parent, child))
        elif mutation == "closed":
            db.execute("UPDATE thread_spawn_edges SET status='closed' WHERE child_thread_id=?", (child,))
        elif mutation == "archived":
            db.execute("UPDATE threads SET archived=1 WHERE id=?", (child,))
        elif mutation == "moved":
            db.execute("UPDATE thread_spawn_edges SET parent_thread_id=? WHERE child_thread_id=?", (parent, leaf))
        else:
            db.execute("UPDATE threads SET rollout_path=? WHERE id=?", (str(old / "sessions" / child), leaf))
    assert not handoff.late_stops(old, new, parent, 100)


@pytest.mark.parametrize("status,tid,quota", [
    ("completed", "first", True), ("interrupted", "first", True),
    ("inProgress", "new", True), ("failed", "first", False),
])
def test_late_stop_does_not_revive_resolved_or_different_target_turn(tree, status, tid, quota):
    old, new, parent, _, _, turn = tree
    turn(new, tid, status, quota=quota, ordinal=2)
    assert not handoff.late_stops(old, new, parent, 100)


def test_fresh_quota_and_same_turn_are_rechecked_after_repair(tree):
    old, new, parent, _, _, turn = tree
    assert not handoff.late_stops(old, new, parent, 101)

    def repair():
        turn(old, "second", ordinal=2)
        turn(new, "second", status="inProgress", ordinal=2)
        return True

    check = handoff.Handoff(old, new, parent, repair, since=100)
    assert check.poll("parent-turn") is None
    assert not check.seen
    assert check.poll("parent-turn") is not None
