import sqlite3
from contextlib import closing

import pytest
from test_log_vacuum_schema import seed

from codexdeck_management.session import log_preview as preview


@pytest.fixture
def path(tmp_path, monkeypatch):
    monkeypatch.setattr(preview, "busy_logs", lambda homes: {})
    path = tmp_path / preview.NAME
    seed(path)
    return path


def status(path):
    return preview.inspect_logs([path.parent])[0]["status"]


def test_no_sidecars(path):
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA journal_mode=WAL")
    assert status(path) == "small"
    assert list(path.parent.iterdir()) == [path]
    path.with_name(path.name + "-wal").write_bytes(b"fixture")
    assert status(path) == "busy"


@pytest.mark.parametrize("suffix", ["", "-wal", "-shm", "-journal"])
@pytest.mark.parametrize("hard", [False, True])
def test_links(path, suffix, hard):
    other = path.parent / "other"
    other.touch()
    linked = path.with_name(path.name + suffix)
    linked.unlink(missing_ok=True)
    if hard:
        linked.hardlink_to(other)
    else:
        linked.symlink_to(other)
    assert status(path) == "unsafe"


def test_scope(path, monkeypatch):
    alias = path.parent / "alias"
    alias.symlink_to(path.parent)
    assert status(alias / path.name) == "unsafe"
    monkeypatch.setenv("CODEX_SQLITE_HOME", str(path.parent))
    assert status(path) == "unsafe"
    monkeypatch.delenv("CODEX_SQLITE_HOME")
    (path.parent / "config.toml").write_text('sqlite_home = "elsewhere"')
    assert status(path) == "unsafe"


def test_other_schema(path):
    path.rename(path.parent / "logs_3.sqlite")
    assert status(path) == "unsupported"


def test_thresholds(path, monkeypatch):
    with closing(sqlite3.connect(path)) as db:
        db.execute("UPDATE logs SET feedback_log_body=zeroblob(100000)")
        db.commit()
        db.execute("UPDATE logs SET feedback_log_body=NULL")
        db.commit()
    assert status(path) == "small"
    monkeypatch.setattr(preview, "MIN_FREE", 1)
    assert status(path) == "ready"
    monkeypatch.setattr(preview.shutil, "disk_usage", lambda home: type("Usage", (), dict(free=0)))
    assert status(path) == "space"


def test_reverse_alias(path, monkeypatch):
    monkeypatch.setenv("HOME", str(path.parent))
    other = path.parent / ".multicodex" / "peer"
    other.mkdir(parents=True)
    (other / path.name).symlink_to(path)
    assert status(path) == "unsafe"


def test_unknown_sidecar(path):
    path.with_name(path.name + "-other").touch()
    assert status(path) == "unsupported"
