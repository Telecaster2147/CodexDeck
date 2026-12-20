import json
import sqlite3
from contextlib import closing

import pytest
from test_session_deletion_guards import row, shared_homes
from test_sessions import MAIN, OLD, library
from test_sessions import sessions as sessions

from codexdeck_management import sessions as backend
from codexdeck_management.session import delete_journal, delete_turn_metadata

pytestmark = pytest.mark.usefixtures("sessions")


def cache(home, version=4096):
    path = home / delete_turn_metadata.CACHE_NAME
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.executescript(f"""
            PRAGMA user_version={version};
            CREATE TABLE turns (
                id INTEGER PRIMARY KEY,
                rollout TEXT NOT NULL, turn_id TEXT NOT NULL,
                position INTEGER NOT NULL, final_agent_ordinal INTEGER,
                UNIQUE(rollout,turn_id)
            );
            CREATE INDEX private_turns ON turns(rollout) WHERE position<0;
            CREATE TABLE facts (
                turn INTEGER NOT NULL REFERENCES turns(id) ON DELETE CASCADE,
                ordinal INTEGER NOT NULL, fact_index INTEGER NOT NULL, item_id TEXT,
                payload BLOB,
                PRIMARY KEY(turn,ordinal,fact_index)
            );
            CREATE INDEX unsupported ON facts(turn) WHERE payload IS NULL;
        """)
        conn.executemany("INSERT INTO turns VALUES (?, ?, ?, ?, NULL)", [
            (1, OLD, "completed", 3), (2, OLD, "private", -1), (3, MAIN, "unrelated", 2),
        ])
        conn.executemany("INSERT INTO facts VALUES (?, 0, 0, NULL, ?)",
                         [(i, b"private annotation") for i in (1, 2, 3)])
    return path


def contents(path):
    with closing(sqlite3.connect(path)) as conn:
        return (
            [r[0] for r in conn.execute("SELECT id FROM turns ORDER BY id")],
            [r[0] for r in conn.execute("SELECT turn FROM facts ORDER BY turn")],
        )


def test_shared_deletion_only_retires_verified_cache_rows(tmp_path):
    first, peer = shared_homes(tmp_path)
    separate = tmp_path / "separate"
    separate.mkdir()
    [other] = library(separate, 1)
    caches = [cache(item) for item in (first, peer, other)]
    assert backend.main(["delete", OLD, "--json"]) == 0
    assert all(contents(path) == ([1, 2, 3], [1, 2, 3]) for path in caches)
    assert backend.main(["delete", OLD, "-e", "--json"]) == 0
    assert [contents(path) for path in caches] == [
        ([3], [3]), ([3], [3]), ([1, 2, 3], [1, 2, 3]),
    ]


def test_sync_and_ghost_deletion_leave_cache_untouched(tmp_path):
    first, peer = shared_homes(tmp_path)
    path = cache(first)
    assert backend.main(["sync", "-e", "--json"]) == 0
    assert not (peer / path.name).exists()
    (first / "archived_sessions" / f"rollout-{OLD}.jsonl").unlink()
    assert backend.main(["prune-ghosts", "-e", "--json"]) == 0
    assert row(first, OLD) is None
    assert contents(path) == ([1, 2, 3], [1, 2, 3])


def test_unknown_format_and_linked_database_are_preserved(tmp_path):
    first, peer = shared_homes(tmp_path)
    path = cache(first, version=4097)
    (peer / path.name).symlink_to(path)
    assert backend.main(["delete", OLD, "-e", "--json"]) == 0
    assert row(first, OLD) is None
    assert contents(path) == ([1, 2, 3], [1, 2, 3])


@pytest.mark.parametrize("stage", ["partial", "modified", "legacy"])
def test_recovery_uses_pre_deletion_cache_evidence(tmp_path, monkeypatch, capsys, stage):
    first, peer = shared_homes(tmp_path)
    a, b = cache(first), cache(peer)

    def interrupt(home, homes, data):
        if stage == "partial":
            delete_turn_metadata.finish(first, data["turn_metadata"][str(first)], [OLD])
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(delete_journal, "finish_new", interrupt)
        assert backend.main(["delete", OLD, "-e", "--json"]) == 130
    journal = first / delete_journal.JOURNAL
    assert b"private annotation" not in journal.read_bytes()
    if stage == "modified":
        with closing(sqlite3.connect(b)) as conn, conn:
            conn.execute("UPDATE facts SET payload='new cache generation' WHERE turn=1")
    if stage == "legacy":
        data = json.loads(journal.read_bytes())
        data.pop("turn_metadata")
        journal.write_text(json.dumps(data))
    capsys.readouterr()
    assert backend.main(["recover-deletions", "-e", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["deleted"] == int(stage != "modified")
    expected = ([3], [3]) if stage == "partial" else ([1, 2, 3], [1, 2, 3])
    assert contents(a) == contents(b) == expected
