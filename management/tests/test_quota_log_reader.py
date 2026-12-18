import sqlite3
from contextlib import closing

from codex_auto import quota_events


def test_window_log_reader_keeps_late_evidence_and_rechecks_replaced_db(tmp_path, monkeypatch):
    path = tmp_path / "logs_2.sqlite"
    original = quota_events._read_quota
    scanned = []

    def record(*args, **kwargs):
        scanned.append(kwargs["after"])
        return original(*args, **kwargs)

    monkeypatch.setattr(quota_events, "_read_quota", record)

    def create(db):
        db.execute(
            "CREATE TABLE logs(id INTEGER PRIMARY KEY AUTOINCREMENT, ts, ts_nanos, "
            "target, thread_id, feedback_log_body)"
        )

    def append(db, thread, turn):
        with db:
            db.execute(
                "INSERT INTO logs VALUES(NULL,30,0,'codex_core::session::turn',?,?)",
                (thread, f"turn.id={turn}}}: Turn error: You’ve hit your usage limit. Try again in 1 minute."),
            )

    reader = quota_events.QuotaLogReader(tmp_path, 1)
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA journal_mode=WAL").fetchone()
        create(db)
        append(db, "child", "pending")
        assert reader.read("main", "pending") is None
        assert reader.read("main", "pending") is None
        assert scanned == [None]
        append(db, "main", "pending")
        assert reader.read("main", "pending").until == 90
        assert scanned == [None, 1]
        assert reader.read("main", "next") is None

    replacement = tmp_path / "replacement.sqlite"
    with closing(sqlite3.connect(replacement)) as db:
        create(db)
        append(db, "main", "next")
    replacement.replace(path)
    assert reader.read("main", "next").until == 90
    assert scanned[-1] is None
