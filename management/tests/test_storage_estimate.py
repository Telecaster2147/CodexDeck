import threading

import pytest

from codex_auto import space
from codexdeck_management import storage_estimate, storage_report


def test_summary_reuses_dedup_without_execution(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    paths = []
    for home in (tmp_path / ".codex", tmp_path / ".multicodex" / "second"):
        path = home / space.REMOTE_CACHE / "tool/1.0.0/assets/icon.png"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"fixture")
        paths.append(path)
    expected = paths[0].stat().st_blocks * 512
    for stop in (None, threading.Event()):
        data = storage_report.analyze(stop=stop)
        assert data["homes"] == 2
        assert data["categories"]["plugins"] == 2 * expected
        assert data["dedup"] == expected and data["history"] == 0
        assert not paths[0].samefile(paths[1])
        assert str(tmp_path) not in str(data)


def test_failed_estimates_are_not_reported_as_zero(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    root = tmp_path / ".codex"
    (root / "packages").mkdir(parents=True)
    (root / "packages/asset").write_bytes(b"asset")
    (root / "thread_history_1.sqlite").write_bytes(b"invalid")
    monkeypatch.setattr(space, "estimate_installs", lambda homes: None)
    data = storage_report.analyze()
    assert data["history"] is data["dedup"] is None
    assert "sensitive" not in str(data)
    stop = threading.Event()
    stop.set()
    with pytest.raises(InterruptedError):
        storage_estimate.estimates({}, {}, stop)
    with pytest.raises(InterruptedError):
        storage_report.analyze(stop=stop)


def test_idle_wal_history_scan_creates_no_sidecars(tmp_path, monkeypatch):
    import sqlite3
    from contextlib import closing

    monkeypatch.setenv("HOME", str(tmp_path))
    homes = [tmp_path / ".codex", tmp_path / ".multicodex" / "west"]
    for home in homes:
        home.mkdir(parents=True)
        path = home / "thread_history_1.sqlite"
        with closing(sqlite3.connect(path)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE data(value TEXT)")
    # Unknown layouts are protected even when other estimates succeed.
    before = set(tmp_path.rglob("*"))
    for stop in (None, threading.Event()):
        assert storage_report.analyze(stop=stop)["history"] is None
        assert set(tmp_path.rglob("*")) == before
    (homes[1] / "sessions").symlink_to(tmp_path)
    assert storage_report.analyze()["history"] is None


def test_analysis_releases_installer_lock_before_hashing(tmp_path, monkeypatch):
    import fcntl

    monkeypatch.setenv("HOME", str(tmp_path))
    locks = []
    for name in (".codex", ".multicodex/second"):
        base = tmp_path / name / space.PACKAGE
        release = base / "releases/1.0.0"
        (release / "bin").mkdir(parents=True)
        (release / "codex-package.json").write_text("{}")
        (release / "bin/program").write_bytes(b"same")
        lock = base / "install.lock"
        lock.touch()
        locks.append(lock)

    original = space.hashlib.file_digest
    checked = []

    def probe(stream, algorithm):
        for path in locks:
            with path.open("rb") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        checked.append(stream.name)
        return original(stream, algorithm)

    monkeypatch.setattr(space.hashlib, "file_digest", probe)
    assert storage_report.analyze()["dedup"] > 0
    assert len(checked) == 2
    with locks[0].open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert storage_report.analyze()["dedup"] is None
