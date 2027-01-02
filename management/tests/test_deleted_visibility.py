"""Only current, confirmed native deletions may hide stale replica rows."""

import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest
from test_session_sync import pair as pair
from test_session_sync import record
from test_sessions import MAIN

from codex_auto import session_sync


@pytest.fixture
def missing(pair):
    source, target = pair
    assert session_sync.refresh(target)
    original = record(target)
    assert original
    path = next((source / "sessions").iterdir())
    content = path.read_bytes()
    path.unlink()
    yield source, target, path, content
    assert record(target) == original


def remove_row(source, delay=0):
    with closing(sqlite3.connect(source / "state_5.sqlite")) as db, db:
        row = db.execute("SELECT * FROM threads WHERE id=?", (MAIN,)).fetchone()
        assert row
        db.execute("DELETE FROM threads WHERE id=?", (MAIN,))
        if delay:
            time.sleep(delay)
    return row


def await_hidden(target):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if MAIN in session_sync.hidden(target):
            return
        time.sleep(0.03)
    pytest.fail("Native deletion was not confirmed after source commit")


@pytest.mark.parametrize("delay", [0.1, 0.3])
def test_deleted_before_source_commit(missing, delay):
    source, target, _, _ = missing
    with ThreadPoolExecutor(max_workers=1) as pool:
        session_sync.deleted(source, MAIN)
        commit = pool.submit(remove_row, source, delay)
        await_hidden(target)
        assert record(source) is None
        commit.result()


def test_replaced_source_does_not_inherit_a_queued_delete(missing):
    from codexdeck_management.session import live_deleted

    source, target, *_ = missing
    remove_row(source)
    token = live_deleted.source_key(source)
    db = source / "state_5.sqlite"
    backup = source / "replaced"
    db.rename(backup)
    db.write_bytes(backup.read_bytes())
    assert not live_deleted.confirm(source, {MAIN}, token)
    assert not session_sync.hidden(target)
