import json
import sqlite3
from contextlib import closing

from test_maintenance import sandbox as sandbox

from codexdeck_management import sessions


def test_preview_includes_wal_and_reports_busy_without_data_loss(sandbox, capsys):
    home = sandbox[0]
    path = home / "state_5.sqlite"
    args = ["--codex-home", str(home), "vacuum", "--json"]
    with closing(sqlite3.connect(path)) as writer, closing(sqlite3.connect(path)) as reader:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE extra(value BLOB)")
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM extra").fetchone()
        writer.execute("INSERT INTO extra VALUES(zeroblob(90000))")
        writer.commit()
        assert sessions.main(args) == 0
        preview = json.loads(capsys.readouterr().out)["targets"][0]
        assert preview["wal_bytes"] > 0
        assert preview["bytes"] == preview["db_bytes"] + preview["wal_bytes"]
        assert sessions.main([*args, "-e"]) == 2
        report = json.loads(capsys.readouterr().out)
        assert report["failed"] and not report["targets"][0]["compacted"]
        reader.rollback()
        assert sessions.main([*args, "-e"]) == 0
        result = json.loads(capsys.readouterr().out)
        assert result["targets"][0]["compacted"]
        assert result["saved"] == preview["bytes"] - result["targets"][0]["after_bytes"]
        assert writer.execute("SELECT length(value) FROM extra").fetchone()[0] == 90000


def test_vacuum_releases_lock_between_databases(sandbox, monkeypatch, capsys):
    from codexdeck_management.session import vacuum as sessions_vacuum

    seen = []
    original = sessions_vacuum._compact

    def check(args, homes, row):
        with sessions.session_changes():
            seen.append(row["path"])
        original(args, homes, row)

    monkeypatch.setattr(sessions_vacuum, "_compact", check)
    assert sessions.main(["vacuum", "--all-homes", "-e", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert len(seen) >= 2
    assert seen == [row["path"] for row in result["targets"]]
    assert all(row["compacted"] for row in result["targets"])
