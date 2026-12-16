import sqlite3
import time
from unittest.mock import patch

from codex_auto import storage
from codex_auto.watch import EventWatch


def test_watch_reports_capacity(tmp_path, capsys):
    watch = EventWatch(tmp_path)
    db = sqlite3.connect(tmp_path / "logs_1.sqlite")
    db.execute(
        "CREATE TABLE logs(id INTEGER, thread_id TEXT, target TEXT, feedback_log_body TEXT, ts INTEGER)"
    )
    db.execute(
        "INSERT INTO logs VALUES(7, 'thread-1', 'codex_core::responses_retry', 'model=gpt-6.2-sol Selected model is at capacity', unixepoch())"
    )
    db.commit()
    db.close()
    watch.poll()
    output = capsys.readouterr().out
    assert "CAPACITY event=7" in output


def test_watch_does_not_emit_same_capacity_twice(tmp_path, capsys):
    watch = EventWatch(tmp_path)
    db = sqlite3.connect(tmp_path / "logs_1.sqlite")
    db.execute(
        "CREATE TABLE logs(id INTEGER, thread_id TEXT, target TEXT, feedback_log_body TEXT, ts INTEGER)"
    )
    db.execute(
        "INSERT INTO logs VALUES(7, 'thread-1', 'codex_core::responses_retry', 'serverOverloaded', unixepoch())"
    )
    db.commit()
    db.close()
    watch.poll()
    watch.poll()
    assert capsys.readouterr().out.count("CAPACITY event=7") == 1


def test_watch_is_read_only(tmp_path, monkeypatch):
    watch = EventWatch(tmp_path)
    monkeypatch.setattr(watch, "poll", lambda: None)
    with patch("codex_auto.watch.time.sleep", side_effect=KeyboardInterrupt):
        assert watch.run() == 0


def test_log_prunes_after_72_hours_and_watch_reads_the_replacement(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "AUTO_DIR", tmp_path)
    monkeypatch.setattr("codex_auto.watch.AUTO_DIR", tmp_path)
    now = int(time.time())
    clock = [now - 3 * 86400]
    monkeypatch.setattr(storage.time, "time", lambda: clock[0])
    storage.log_note(tmp_path, "expires first")
    clock[0] += 1
    storage.log_note(tmp_path, "expires second")
    clock[0] = now
    storage.log_note(tmp_path, "recent")
    path = tmp_path / "codex-auto.log"
    assert "expires first" in path.read_text()
    watch = EventWatch(tmp_path)
    watch.auto_log()
    assert any("recent" in event for event in watch.events)
    watch.events.clear()

    clock[0] += 1
    storage.prune_auto_log()
    assert "expires first" not in path.read_text()
    assert "expires second" in path.read_text()
    clock[0] += 1
    storage.log_note(tmp_path, "after prune")
    assert path.read_text().count("\n") == 2
    watch.auto_log()
    assert [event.split()[-2:] for event in watch.events] == [["after", "prune"]]


def test_watch_only_shortens_displayed_home(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "AUTO_DIR", tmp_path)
    monkeypatch.setattr("codex_auto.watch.AUTO_DIR", tmp_path)
    home = tmp_path / ".multicodex" / "sample"
    storage.log_note(tmp_path / "other" / "sample", "other event")
    storage.log_note(home, "active event")
    watch = EventWatch(home)
    watch.auto_log()
    assert len(watch.events) == 1 and "profile=sample active event" in watch.events[0]
    assert str(home) not in watch.events[0]
    assert str(home) in watch.log_path.read_text()


def test_repeated_notes_only_rescan_when_external_content_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "AUTO_DIR", tmp_path)
    path = tmp_path / "codex-auto.log"
    db = tmp_path / "logs_2.sqlite"
    db.write_bytes(b"native")
    backup = tmp_path / ".session-sync-backup-sample"
    backup.mkdir()
    (backup / "index").write_bytes(b"backup")
    scans = []
    original = storage.time.strptime

    def counted(*args):
        scans.append(1)
        return original(*args)

    monkeypatch.setattr(storage.time, "strptime", counted)
    for i in range(32):
        storage.log_note(tmp_path, str(i))
    assert len(scans) <= 2
    with path.open("ab") as stream:
        stream.write(b"[2001-01-01 01:00:00] expired\n")
    storage.log_note(tmp_path, "after external change")
    assert len(scans) >= 33 and len(path.read_bytes().splitlines()) == 33
    assert b"expired" not in path.read_bytes()
    assert db.read_bytes() == b"native"
    assert (backup / "index").read_bytes() == b"backup"
