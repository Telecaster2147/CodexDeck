import sqlite3
from contextlib import closing

import pytest

from codexdeck_management.session.log_schema import _SCHEMA, check_schema, verify_logs


def seed(path):
    with closing(sqlite3.connect(path)) as db:
        db.executescript(";".join(sql for sql in _SCHEMA if "sqlite_sequence" not in sql))
        db.execute("INSERT INTO logs(ts,ts_nanos,level,target) VALUES (1,0,'info','fixture')")
        db.commit()


@pytest.mark.parametrize("change", [
    "CREATE TABLE other(id)",
    "DROP INDEX idx_logs_ts",
    "CREATE TRIGGER t AFTER INSERT ON logs BEGIN DELETE FROM logs; END",
    "ALTER TABLE logs ADD COLUMN message TEXT",
])
def test_unknown_schema(tmp_path, change):
    path = tmp_path / "logs_2.sqlite"
    seed(path)
    with closing(sqlite3.connect(path)) as db:
        db.execute(change)
        with pytest.raises(RuntimeError, match="unsupported"):
            check_schema(db)


def test_log_content_and_sequence(tmp_path):
    path = tmp_path / "logs_2.sqlite"
    seed(path)
    with closing(sqlite3.connect(path)) as db:
        original = verify_logs(db)
        db.execute("UPDATE logs SET level='debug'")
        updated = verify_logs(db)
        assert original != updated
        db.execute("UPDATE sqlite_sequence SET seq=8")
        assert updated != verify_logs(db)
        db.execute("UPDATE sqlite_sequence SET seq=0")
        with pytest.raises(RuntimeError, match="invalid"):
            verify_logs(db)
