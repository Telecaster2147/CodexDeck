import json
import sqlite3
from collections import Counter
from contextlib import closing, contextmanager

import pytest
from test_sessions import CHILD, MAIN, library, sessions  # noqa: F401

from codexdeck_management import sessions as backend
from codexdeck_management.session import catalog as sessions_catalog
from codexdeck_management.session import spawn as sessions_spawn

pytestmark = pytest.mark.usefixtures("sessions")


def test_scoped_spawn_read_limits_rows_and_keeps_external_parent(tmp_path):
    db = tmp_path / "state_5.sqlite"
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("CREATE TABLE threads(id TEXT PRIMARY KEY)")
        conn.execute("CREATE TABLE thread_spawn_edges(child_thread_id,parent_thread_id,status)")
        conn.executemany("INSERT INTO threads VALUES (?)", [(str(i),) for i in range(1100)])
        conn.execute("INSERT INTO thread_spawn_edges VALUES ('502','outside','open')")
        conn.execute("INSERT INTO thread_spawn_edges VALUES ('1000','502','closed')")
    ids = {str(i) for i in range(1000)}
    rows, edges = backend.spawn_index_rows(db, ids)
    assert rows.keys() == ids
    assert edges == {"502": ("outside", "open")}
    assert backend.spawn_index_rows(db, set()) == ({}, {})


def test_resume_scans_each_header_once_without_a_subagent(tmp_path, monkeypatch, capsys):
    library(tmp_path, 1, size=50)
    read = sessions_catalog.read_rollout_header
    opened = Counter()
    scan = backend.session_files
    scans = []

    def count(path):
        opened[path] += 1
        return read(path)

    def count_scan(home, **kwargs):
        scans.append(home)
        return scan(home, **kwargs)

    monkeypatch.setattr(sessions_catalog, "read_rollout_header", count)
    monkeypatch.setattr(sessions_spawn, "session_files", count_scan)
    assert backend.main(["repair-spawn-index", MAIN, "-e", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["edges"] == 0
    assert len(opened) == 50 and set(opened.values()) == {1}
    assert scans == [tmp_path / ".codex"]


@pytest.mark.parametrize("mutation", ["append", "replace", "add_child"])
def test_spawn_rechecks_file_generation_and_tree_under_writer_lock(tmp_path, monkeypatch, mutation):
    donor, target = library(tmp_path, 2)
    (target / "sessions").symlink_to(donor / "sessions")
    child = next((donor / "sessions").glob(f"*{CHILD}*"))
    header = json.dumps({"type": "session_meta", "payload": {
        "id": CHILD, "source": {"subagent": {"thread_spawn": {"parent_thread_id": MAIN}}},
    }}) + "\n"
    child.write_text(header)
    for home in (donor, target):
        with closing(sqlite3.connect(home / "state_5.sqlite")) as db, db:
            db.execute("ALTER TABLE thread_spawn_edges ADD COLUMN status DEFAULT 'closed'")
            db.execute("CREATE UNIQUE INDEX child ON thread_spawn_edges(child_thread_id)")
            if home == target:
                db.execute("DELETE FROM thread_spawn_edges")

    lock = backend.lock_thread_writer

    @contextmanager
    def mutate(home, tid):
        with lock(home, tid):
            if tid == CHILD:
                if mutation == "append":
                    with child.open("a") as stream:
                        stream.write('{"type": "event_msg"}\n')
                elif mutation == "replace":
                    replacement = child.with_suffix(".new")
                    replacement.write_text(header)
                    replacement.replace(child)
                else:
                    row = json.loads(header)
                    row["payload"]["id"] = "other"
                    (child.parent / "rollout-other.jsonl").write_text(json.dumps(row))
            yield

    monkeypatch.setattr(sessions_spawn, "lock_thread_writer", mutate)
    assert backend.main(["--codex-home", str(target), "repair-spawn-index", MAIN, "-e"]) == (
        0 if mutation == "append" else 2
    )
    with closing(sqlite3.connect(target / "state_5.sqlite")) as db:
        edges = db.execute("SELECT parent_thread_id, child_thread_id FROM thread_spawn_edges").fetchall()
    assert edges == ([(MAIN, CHILD)] if mutation == "append" else [])
