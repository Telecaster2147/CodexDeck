"""Fail closed on unrecognized native log schemas and verify all logical records."""

import hashlib
import sqlite3

_SCHEMA = (
    """CREATE TABLE _sqlx_migrations (
    version BIGINT PRIMARY KEY,
    description TEXT NOT NULL,
    installed_on TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    success BOOLEAN NOT NULL,
    checksum BLOB NOT NULL,
    execution_time BIGINT NOT NULL
    )""",
    "CREATE TABLE sqlite_sequence(name,seq)",
    """CREATE TABLE logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts INTEGER NOT NULL,
    ts_nanos INTEGER NOT NULL,
    level TEXT NOT NULL,
    target TEXT NOT NULL,
    feedback_log_body TEXT,
    module_path TEXT,
    file TEXT,
    line INTEGER,
    thread_id TEXT,
    process_uuid TEXT,
    estimated_bytes INTEGER NOT NULL DEFAULT 0
    )""",
    "CREATE INDEX idx_logs_ts ON logs(ts DESC, ts_nanos DESC, id DESC)",
    "CREATE INDEX idx_logs_thread_id ON logs(thread_id)",
    "CREATE INDEX idx_logs_thread_id_ts ON logs(thread_id, ts DESC, ts_nanos DESC, id DESC)",
    """CREATE INDEX idx_logs_process_uuid_threadless_ts
    ON logs(process_uuid, ts DESC, ts_nanos DESC, id DESC) WHERE thread_id IS NULL""",
)


def check_schema(db: sqlite3.Connection) -> None:
    db.execute("PRAGMA trusted_schema=OFF")
    expected = sorted(" ".join(sql.split()) for sql in _SCHEMA)
    rows = db.execute("SELECT sql FROM sqlite_schema WHERE sql IS NOT NULL")
    if sorted(" ".join(sql.split()) for sql, in rows) != expected:
        raise RuntimeError("unsupported")
    implicit = db.execute("SELECT name FROM sqlite_schema WHERE sql IS NULL").fetchall()
    if implicit != [("sqlite_autoindex__sqlx_migrations_1",)]:
        raise RuntimeError("unsupported")


def verify_logs(db: sqlite3.Connection) -> bytes:
    check_schema(db)
    if db.execute("PRAGMA integrity_check(1)").fetchone() != ("ok",):
        raise RuntimeError("invalid")
    seq = db.execute("SELECT name, seq FROM sqlite_sequence").fetchall()
    last = db.execute("SELECT max(id) FROM logs").fetchone()[0]
    if seq or last is not None:
        if (len(seq) != 1 or seq[0][0] != "logs" or type(seq[0][1]) is not int
                or seq[0][1] < max(last or 0, 0)):
            raise RuntimeError("invalid")
    digest = hashlib.sha256(repr(seq).encode())
    for query in ("SELECT * FROM _sqlx_migrations ORDER BY version", "SELECT * FROM logs ORDER BY id"):
        for row in db.execute(query):
            digest.update(repr(row).encode())
    return digest.digest()
