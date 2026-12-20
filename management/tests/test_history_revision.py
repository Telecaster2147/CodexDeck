import json
import sqlite3
from contextlib import closing

import pytest
from test_history_space import TID, homes, image_fixture, planned  # noqa: F401, F811
from test_sessions import CHILD, MAIN, library, sessions  # noqa: F401, F811

from codex_auto import history_space
from codex_auto.history_tx import evict, restore
from codexdeck_management import sessions as api
from codexdeck_management.session.history import PROJECTION_TABLE, repair_spawn_history


def history_db(home):
    return closing(sqlite3.connect(home / "thread_history_1.sqlite"))


def add_revision(home, token, *, stale=False, incomplete=False):
    with history_db(home) as db, db:
        db.execute(f"ALTER TABLE {PROJECTION_TABLE} ADD COLUMN items_revision TEXT")
        if not incomplete:
            db.execute(f"ALTER TABLE {PROJECTION_TABLE} ADD COLUMN items_revision_byte_offset INTEGER")
            db.execute(
                f"UPDATE {PROJECTION_TABLE} SET items_revision=?, "
                "items_revision_byte_offset=next_rollout_byte_offset-?",
                (token, int(stale)),
            )


def read_checkpoint(home, tid, *, revision):
    fields = "next_rollout_byte_offset,next_rollout_ordinal"
    if revision:
        fields += ",items_revision,items_revision_byte_offset"
    with history_db(home) as db:
        return db.execute(f"SELECT {fields} FROM {PROJECTION_TABLE} WHERE thread_id=?", (tid,)).fetchone()


@pytest.mark.parametrize("dest_new", [False, True])
def test_mixed_history_maintenance(homes, dest_new):  # noqa: F811
    body = image_fixture(homes)
    _, dest, source = homes
    add_revision(dest if dest_new else source, "original-token", stale=True)
    old_start = read_checkpoint(dest, TID, revision=dest_new)
    donor_before = read_checkpoint(source, TID, revision=not dest_new)
    plans, skipped = planned(homes)
    assert not skipped and len(plans) == 1
    assert read_checkpoint(dest, TID, revision=dest_new) == old_start
    evict(api, plans[0])
    assert read_checkpoint(dest, TID, revision=dest_new) is None

    rows, _ = history_space.inventory(api, homes)
    restore(api, dest, TID, homes, rows, execute=True)
    saved = read_checkpoint(dest, TID, revision=dest_new)
    assert saved[:2] == (body.stat().st_size, 2)
    if dest_new:
        assert len(saved[2]) == 32 and saved[2] != "original-token" and saved[3] == saved[0]
    assert read_checkpoint(source, TID, revision=not dest_new) == donor_before


def test_mixed_preserve_home_keeps_conflicts_and_allocates_local_revision(homes, monkeypatch):  # noqa: F811
    body = image_fixture(homes)
    dest, _, source = homes
    add_revision(dest, "old-dest")
    monkeypatch.setenv("CODEX_APP_SERVER_EXECUTABLE", "/bin/false")
    args = ["--codex-home", str(source), "preserve-home"]
    checkpoint = read_checkpoint(dest, TID, revision=True)
    with history_db(dest) as db, db:
        original, = db.execute("SELECT item_json FROM thread_items").fetchone()
        db.execute("UPDATE thread_items SET item_json='unique'")
    assert api.main(args) == 2
    assert read_checkpoint(dest, TID, revision=True) == checkpoint
    with history_db(dest) as db, db:
        assert db.execute("SELECT item_json FROM thread_items").fetchone() == ("unique",)
        db.execute("UPDATE thread_items SET item_json=?", (original,))
    assert api.main(args) == 0
    saved = read_checkpoint(dest, TID, revision=True)
    assert saved[:2] == (body.stat().st_size, 2)
    assert len(saved[2]) == 32 and saved[2] != checkpoint[2] and saved[3] == saved[0]
    assert api.main(args) == 0
    assert read_checkpoint(dest, TID, revision=True) == saved


def test_partial_revision_schema_does_not_qualify_for_prune(homes):  # noqa: F811
    image_fixture(homes)
    add_revision(homes[1], None, incomplete=True)
    plans, skipped = planned(homes)
    assert not plans and "结构" in skipped[0]["reason"]


@pytest.mark.usefixtures("sessions")
@pytest.mark.parametrize("dest_new", [False, True])
def test_mixed_spawn_history_repairs_only_compatible_prefix(tmp_path, dest_new):
    donor, target = library(tmp_path, 2)
    (target / "sessions").symlink_to(donor / "sessions")
    rollout = next((donor / "sessions").glob(f"*{CHILD}*"))
    rollout.write_text(json.dumps({"type": "session_meta", "payload": {
        "id": CHILD, "source": {"subagent": {"thread_spawn": {"parent_thread_id": MAIN}}}
    }}))
    for home in (donor, target):
        with closing(sqlite3.connect(home / "state_5.sqlite")) as db, db:
            db.execute("ALTER TABLE threads ADD COLUMN history_mode TEXT DEFAULT 'paginated'")
            db.execute("ALTER TABLE thread_spawn_edges ADD COLUMN status TEXT DEFAULT 'closed'")
        with history_db(home) as db, db:
            db.execute("CREATE TABLE thread_turns(thread_id,turn_id,status)")
            db.execute("CREATE TABLE thread_items(thread_id,turn_id,item_id,item_json)")
            db.execute("CREATE TABLE thread_realtime_items(thread_id,item_id,item_json)")
            db.execute(f"CREATE TABLE {PROJECTION_TABLE}(thread_id TEXT PRIMARY KEY,"
                       "next_rollout_byte_offset INTEGER,next_rollout_ordinal INTEGER)")
            db.execute(
                f"CREATE TRIGGER cleanup AFTER DELETE ON {PROJECTION_TABLE} "
                "BEGIN DELETE FROM thread_realtime_items WHERE thread_id=OLD.thread_id; END"
            )
            db.execute("INSERT INTO thread_turns VALUES(?,'t','completed')", (CHILD,))
            db.execute("INSERT INTO thread_items VALUES(?,'t','first','text')", (CHILD,))
            db.execute("INSERT INTO thread_realtime_items VALUES(?,'app','content')", (CHILD,))
            pos = (rollout.stat().st_size, 2) if home == donor else (40, 1)
            db.execute(f"INSERT INTO {PROJECTION_TABLE} VALUES(?,?,?)", (CHILD, *pos))
            if home == donor:
                db.execute("INSERT INTO thread_items VALUES(?,'t','next','text')", (CHILD,))
    add_revision(target if dest_new else donor, "original-token")
    donor_before = read_checkpoint(donor, CHILD, revision=not dest_new)
    with history_db(target) as db, db:
        db.execute("UPDATE thread_items SET item_json='conflict'")
    assert repair_spawn_history(target, MAIN, None, execute=True) == (0, 1)
    with history_db(target) as db, db:
        assert db.execute("SELECT item_json FROM thread_items").fetchall() == [("conflict",)]
        db.execute("UPDATE thread_items SET item_json='text'")

    assert repair_spawn_history(target, MAIN, None, execute=False) == (1, 0)
    assert repair_spawn_history(target, MAIN, None, execute=True) == (1, 0)
    saved = read_checkpoint(target, CHILD, revision=dest_new)
    assert saved[:2] == donor_before[:2]
    if dest_new:
        assert len(saved[2]) == 32 and saved[2] != "original-token" and saved[3] == saved[0]
    assert read_checkpoint(donor, CHILD, revision=not dest_new) == donor_before
    with history_db(target) as db:
        assert db.execute("SELECT item_id FROM thread_items ORDER BY item_id").fetchall() == [("first",), ("next",)]
        assert db.execute("SELECT item_id FROM thread_realtime_items").fetchall() == [("app",)]
    assert repair_spawn_history(target, MAIN, None, execute=True) == (0, 0)
    assert read_checkpoint(target, CHILD, revision=dest_new) == saved
