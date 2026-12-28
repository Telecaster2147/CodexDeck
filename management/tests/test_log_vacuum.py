import sqlite3
from contextlib import closing

import pytest
from test_log_vacuum_schema import seed

from codex_auto.sqlite_space import disk_bytes
from codexdeck_management.session import log_preview, log_vacuum
from codexdeck_management.session.log_schema import verify_logs


@pytest.fixture
def target(tmp_path, monkeypatch):
    monkeypatch.setattr(log_preview, "MIN_FREE", 1)
    monkeypatch.setattr(log_preview, "busy_logs", lambda homes: {})
    monkeypatch.setattr(log_vacuum, "busy_logs", lambda homes: {})
    path = tmp_path / log_preview.NAME
    seed(path)
    with closing(sqlite3.connect(path)) as db:
        db.execute("UPDATE logs SET feedback_log_body=zeroblob(300000)")
        db.commit()
        db.execute("UPDATE logs SET feedback_log_body='synthetic'")
        db.execute("UPDATE sqlite_sequence SET seq=45")
        db.commit()
    return path


def approve(target):
    return log_vacuum.inspect_logs([target.parent])[0]["token"]


@pytest.mark.parametrize("mode", ["WAL", "DELETE"])
def test_preserves_logs(target, mode):
    with closing(sqlite3.connect(target)) as db:
        db.execute("PRAGMA journal_mode=" + mode)
        original = verify_logs(db)
    before = disk_bytes(target)
    result = log_vacuum.compact_log(target.parent, approve(target))
    after = disk_bytes(target)
    assert before > after
    assert result == dict(saved=before - after, before_bytes=before, after_bytes=after)
    with closing(sqlite3.connect(target)) as db:
        assert verify_logs(db) == original


def test_busy(target):
    token = approve(target)
    with closing(sqlite3.connect(target)) as db:
        db.execute("BEGIN IMMEDIATE")
        with pytest.raises(RuntimeError, match="^busy$"):
            log_vacuum.compact_log(target.parent, token)


def test_active_recheck(target, monkeypatch):
    token = approve(target)
    monkeypatch.setattr(log_vacuum, "busy_logs", lambda homes: {target.parent: "active"})
    with pytest.raises(RuntimeError, match="^active$"):
        log_vacuum.compact_log(target.parent, token)


@pytest.mark.parametrize("replace", [False, True])
def test_stale_preview(target, replace):
    token = approve(target)
    if replace:
        staged = target.with_suffix(".staged")
        staged.write_bytes(target.read_bytes())
        staged.replace(target)
    else:
        with closing(sqlite3.connect(target)) as db:
            db.execute("UPDATE logs SET level='warn'")
            db.commit()
    with pytest.raises(RuntimeError, match="^changed$"):
        log_vacuum.compact_log(target.parent, token)


def test_redaction(target, monkeypatch):
    def fail(db):
        raise sqlite3.DatabaseError("synthetic private content")

    monkeypatch.setattr(log_vacuum, "compact", fail)
    with pytest.raises(RuntimeError, match="^invalid$"):
        log_vacuum.compact_log(target.parent, approve(target))


@pytest.mark.parametrize("suffix", ["-wal", "-shm", "-journal"])
def test_sidecars_block_before_lock(target, monkeypatch, suffix):
    token = approve(target)
    target.with_name(target.name + suffix).touch()
    monkeypatch.setattr(log_vacuum.sessions, "history_changes", lambda: pytest.fail("lock"))
    with pytest.raises(RuntimeError, match="^busy$"):
        log_vacuum.compact_log(target.parent, token)
