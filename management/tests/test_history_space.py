import json
import sqlite3
from contextlib import closing
from uuid import UUID

import pytest

from codex_auto import history_plan as plan
from codex_auto import history_space as space
from codexdeck_management import sessions as api

TID = str(UUID(int=301))


@pytest.fixture
def homes(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.delenv("CODEX_SQLITE_HOME", raising=False)
    monkeypatch.setattr(api, "scan_codex_homes", lambda hs: {h: [] for h in hs})
    homes = [tmp_path / ".codex", *(tmp_path / ".multicodex" / n for n in ("old", "latest"))]
    root = homes[0] / "sessions"
    root.mkdir(parents=True)
    body = root / f"rollout-test-{TID}.jsonl"
    meta = dict(id=TID, thread_source="user", history_mode="paginated")
    body.write_text(json.dumps(dict(type="session_meta", ordinal=0, payload=meta)) + "\n"
                    + '{"ordinal":1,"type":"event_msg","payload":{}}\n')
    for h in homes:
        if h != homes[0]:
            h.mkdir(parents=True)
            (h / "sessions").symlink_to(root)
        with closing(sqlite3.connect(h / "state_5.sqlite")) as db, db:
            db.execute("CREATE TABLE threads(id,rollout_path,thread_source,history_mode,archived)")
            db.execute("INSERT INTO threads VALUES(?,?,'user','paginated',0)", (TID, str(body)))
        with closing(sqlite3.connect(h / "thread_history_1.sqlite")) as db, db:
            db.execute("CREATE TABLE thread_items(thread_id, turn_id, item_id, item_type, item_json)")
            db.execute("CREATE TABLE thread_turns(thread_id, turn_id, status, rollout_ordinal)")
            db.execute("CREATE TABLE thread_realtime_items(thread_id, item_id, item_json)")
            db.execute("CREATE TABLE thread_history_projection_state(thread_id, "
                       "next_rollout_byte_offset,next_rollout_ordinal)")
            db.execute("INSERT INTO thread_items VALUES(?,'t','i','imageGeneration',?)", (TID, 'x' * 4096))
            db.execute("INSERT INTO thread_turns VALUES(?,'t','completed',1)", (TID,))
            db.execute("INSERT INTO thread_history_projection_state VALUES(?,?,?)",
                       (TID, body.stat().st_size if h == homes[2] else 40, 2 if h == homes[2] else 1))
    return homes


def test_inventory_uses_content_and_offsets_not_home_order(homes):
    rows, totals = space.inventory(api, homes)
    assert len(rows) == 3 and sum(r["image_bytes"] for r in totals) == 12288
    older, newest = rows[1:]
    path = space.shared_file(api, newest, api.session_files(newest.home))
    with closing(api.open_sqlite_ro(newest.db)) as donor, closing(sqlite3.connect(older.db)) as dest:
        space.verify_prefix(api, older, dest, newest, donor, path)
        dest.execute("UPDATE thread_items SET item_json='unique'")
        with pytest.raises(ValueError, match="冲突"):
            space.verify_prefix(api, older, dest, newest, donor, path)



def image_fixture(homes, *, source="abc"):
    body = next((homes[0] / "sessions").glob("*.jsonl"))
    first = body.read_bytes().splitlines()[0]
    entry = dict(type="Extension", kind="image_gen.generation", id="i", result=source)
    event = dict(type="event_msg", ordinal=1, payload=dict(type="item_completed", item=entry))
    body.write_bytes(first + b"\n" + json.dumps(event).encode() + b"\n")
    for home in homes:
        with closing(sqlite3.connect(home / "thread_history_1.sqlite")) as db, db:
            db.execute("UPDATE thread_items SET item_json=?", (json.dumps(dict(result="abc")),))
            if home == homes[-1]:
                db.execute("UPDATE thread_history_projection_state SET next_rollout_byte_offset=?",
                           (body.stat().st_size,))
    return body


def planned(homes, **kwargs):
    records, _ = space.inventory(api, homes)
    return plan.plan(api, homes, records, min_mib=0, hours=0, **kwargs)


def test_latest_not_primary_is_retained_and_only_idle_peers_qualify(homes, monkeypatch):
    image_fixture(homes)
    plans, skipped = planned(homes)
    assert not skipped
    assert [(r.home, d.home) for r, d, *_ in plans] == [(homes[1], homes[2])]
    monkeypatch.setattr(api, "scan_codex_homes", lambda hs: {h: [(1, "active")] for h in hs})
    plans, skipped = planned(homes)
    assert not plans and "活动" in skipped[0]["reason"]


def test_reject_mismatched_inline_image_or_stale_donor(homes):
    path = image_fixture(homes, source="different")
    plans, skipped = planned(homes)
    assert not plans and "图片" in skipped[0]["reason"]
    with path.open("ab") as out:
        out.write(b'{}\n')
    plans, skipped = planned(homes)
    assert not plans and "末尾" in skipped[0]["reason"]


def test_remove_projection_only_and_reject_live_writer(homes):
    from codex_auto.history_tx import evict

    path = image_fixture(homes)
    original = path.read_bytes()
    item = planned(homes)[0][0]
    with api.lock_thread_writer(homes[-1], TID), pytest.raises(RuntimeError, match="写入"):
        evict(api, item)
    assert len(space.inventory(api, homes)[0]) == 3
    with closing(sqlite3.connect(item[0].db)) as db, db:
        db.execute("INSERT INTO thread_items VALUES('neighbor','t','i','text','original')")
    assert not evict(api, item)["warning"]
    assert path.read_bytes() == original
    assert [r.home for r in space.inventory(api, homes, TID)[0]] == [homes[0], homes[2]]
    with closing(api.open_sqlite_ro(item[0].db)) as db:
        assert db.execute("SELECT item_json FROM thread_items").fetchone()[0] == "original"
        assert db.execute("SELECT count(*) FROM thread_history_projection_state").fetchone()[0] == 0
    assert planned(homes)[0] == []


def test_revalidate_after_preview(homes):
    from codex_auto.history_tx import evict

    path = image_fixture(homes)
    item = planned(homes)[0][0]
    path.write_bytes(path.read_bytes() + b"\n")
    with pytest.raises(RuntimeError, match="变化"):
        evict(api, item)
    assert len(space.inventory(api, homes)[0]) == 3


def test_restore_from_latest_peer_without_overwriting_local_writes(homes):
    from codex_auto.history_tx import evict, restore

    body = image_fixture(homes)
    stamp = space.signature(body)
    evict(api, planned(homes)[0][0])
    rows = space.inventory(api, homes)[0]
    info = restore(api, homes[1], TID, homes, rows, execute=False)
    assert info["source"] == "latest"
    assert restore(api, homes[1], TID, homes, rows, execute=True) == info
    assert space.signature(body) == stamp
    with pytest.raises(ValueError, match="拒绝覆盖"):
        restore(api, homes[1], TID, homes, rows, execute=True)
    assert len(space.inventory(api, homes)[0]) == 3


def test_history_commands_from_sessions_and_shared_scope(homes, capsys):
    image_fixture(homes)
    assert api.main(["history-stats", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["threads"][0]["copies"] == 3
    args = ["prune-history", "--min-mib", "0", "--hours", "0", "--thread", TID, "--json"]
    assert api.main(args) == 0
    assert json.loads(capsys.readouterr().out)["targets"][0]["keep"] == "latest"
    assert api.main([*args, "-e"]) == 0
    assert json.loads(capsys.readouterr().out)["execute"]
    assert api.main(["restore-history", "--thread", TID]) == 2
    assert api.main(["--codex-home", str(homes[1]), "restore-history", "--thread", TID, "-e"]) == 0


def test_replacement_database_or_missing_ordinal_stops_cleanup(homes):
    import shutil

    from codex_auto.history_tx import evict

    body = image_fixture(homes)
    item = planned(homes)[0][0]
    donor = item[1].db
    saved = donor.with_suffix(".saved")
    donor.rename(saved)
    shutil.copyfile(saved, donor)
    with pytest.raises(RuntimeError, match="数据库"):
        evict(api, item)
    assert len(space.inventory(api, homes)[0]) == 3
    body.write_bytes(body.read_bytes().replace(b'"ordinal": 0', b'"ordinal": 1'))
    assert not planned(homes)[0]


def test_previews_never_write_and_live_goals_block_eviction(homes, monkeypatch):
    image_fixture(homes)
    state = {p: p.stat().st_mtime_ns for h in homes for p in h.glob("*.sqlite")}
    monkeypatch.setattr(api, "read_goals", lambda h: {
        TID: ((TID, "goal", "current", "active"), False)
    } if h == homes[0] else {})
    plans, skipped = planned(homes)
    assert not plans and "Goal" in skipped[0]["reason"]
    assert all(p.stat().st_mtime_ns == ts for p, ts in state.items())


@pytest.mark.parametrize("different", [True, False])
def test_native_trigger_is_verified_by_definition(homes, different):
    from codex_auto.history_tx import evict

    image_fixture(homes)
    item = planned(homes)[0][0]
    condition = "" if different else " WHERE thread_id = OLD.thread_id"
    with closing(sqlite3.connect(item[0].db)) as db, db:
        db.execute("CREATE TRIGGER thread_realtime_items_projection_cleanup "
                   "AFTER DELETE ON thread_history_projection_state BEGIN "
                   f"DELETE FROM thread_realtime_items{condition}; END")
    if different:
        with pytest.raises(ValueError, match="触发器"):
            evict(api, item)
        assert len(space.inventory(api, homes)[0]) == 3
    else:
        assert not evict(api, item)["warning"]


def test_slow_scan_yields_the_global_lock_but_eviction_owns_it(homes, monkeypatch):
    from codex_auto import history_cli

    image_fixture(homes)
    inventory = history_cli.inventory
    validate = space.verify_prefix
    stages = []

    def scan(*args):
        with api.session_changes():
            stages.append("read")
        return inventory(*args)

    def verify(*args):
        with pytest.raises(RuntimeError, match="写入操作"):
            with api.session_changes():
                pass
        stages.append("commit")
        return validate(*args)

    monkeypatch.setattr(history_cli, "inventory", scan)
    monkeypatch.setattr("codex_auto.history_tx.verify_prefix", verify)
    assert api.main(["prune-history", "--min-mib", "0", "--hours", "0", "-e"]) == 0
    assert stages == ["read", "commit"]


def test_primary_home_alias_is_protected_in_preview_and_at_commit(homes):
    from codex_auto.history_tx import evict

    image_fixture(homes)
    primary = homes[0]
    physical = primary.with_name("physical")
    primary.rename(physical)
    primary.symlink_to(physical)
    managed = api.managed_session_homes()
    plans, skipped = planned(managed)
    assert not skipped
    assert [item[0].home for item in plans] == [homes[1]]
    _, donor, body, stamp, peers, identities, images = plans[0]
    row = next(row for row in space.inventory(api, managed)[0] if row.home == physical)
    with pytest.raises(ValueError, match="主 Home"):
        evict(api, (row, donor, body, stamp, peers, {**identities, row.db: space.signature(row.db)[:2]}, images))
    assert len(space.inventory(api, managed)[0]) == 3


def another_thread(homes, body):
    tid = str(UUID(int=302))
    second = body.with_name(body.name.replace(TID, tid))
    second.write_bytes(body.read_bytes().replace(TID.encode(), tid.encode()))
    for home in homes:
        with closing(sqlite3.connect(home / "state_5.sqlite")) as db, db:
            db.execute("INSERT INTO threads VALUES(?,?,'user','paginated',0)", (tid, str(second)))
        with closing(sqlite3.connect(home / "thread_history_1.sqlite")) as db, db:
            for table in api.HISTORY_TABLES:
                columns = api.history_layout(db)[table]
                db.execute(f"INSERT INTO {table} SELECT ?, {', '.join(columns[1:])} "
                           f"FROM {table} WHERE thread_id=?", (tid, TID))
    return tid


@pytest.mark.parametrize("tail,valid", [
    (b'{"ordinal":0,"type":"event_msg","payload":{}}', True),
    (b'[]', False), (b'{"ordinal":', False),
    (b'{"ordinal":1,"type":"event_msg","payload":[]}', False),
    (b'{"type":"event_msg","payload":{}}', False),
])
def test_rollout_validation_interleaving_and_thread_local_damage(homes, tail, valid):
    body = image_fixture(homes)
    next_tid = another_thread(homes, body)
    with body.open("ab") as stream:
        stream.write(tail + b"\n")
    with closing(sqlite3.connect(homes[-1] / "thread_history_1.sqlite")) as db, db:
        db.execute("UPDATE thread_history_projection_state SET next_rollout_byte_offset=? WHERE thread_id=?",
                   (body.stat().st_size, TID))

    plans, skipped = planned(homes)
    assert {item[0].tid for item in plans} == ({TID, next_tid} if valid else {next_tid})
    assert [s["thread"] for s in skipped] == ([] if valid else [TID])


def test_eviction_rejects_cascading_foreign_keys(homes):
    from codex_auto.history_tx import evict

    image_fixture(homes)
    item = planned(homes)[0][0]
    with closing(sqlite3.connect(item[0].db)) as db:
        with db:
            db.execute("CREATE UNIQUE INDEX uniques ON thread_history_projection_state(thread_id)")
            db.execute("CREATE TABLE links(tid REFERENCES thread_history_projection_state(thread_id) ON DELETE CASCADE)")
            db.execute("INSERT INTO links VALUES(?)", (TID,))
        with pytest.raises(ValueError, match="外键"):
            evict(api, item)
        assert db.execute("SELECT tid FROM links").fetchall() == [(TID,)]
        assert db.execute("SELECT thread_id FROM thread_items").fetchall() == [(TID,)]


def test_restore_rechecks_images_in_copy_snapshot(homes, monkeypatch):
    from codex_auto import history_tx as tx

    image_fixture(homes)
    tx.evict(api, planned(homes)[0][0])
    records = space.inventory(api, homes, TID)[0]
    original = tx._check_images

    def replace_after_preview(source, donor, path):
        images = original(source, donor, path)
        with closing(sqlite3.connect(donor.db)) as db, db:
            db.execute("UPDATE thread_items SET item_json=?", (json.dumps(dict(result="different")),))
        return images

    monkeypatch.setattr(tx, "_check_images", replace_after_preview)
    with pytest.raises(ValueError, match="图片"):
        tx.restore(api, homes[1], TID, homes, records, execute=True)
    assert space.inventory(api, [homes[1]], TID)[0] == []


def test_busy_wal_reports_committed_eviction_and_net_allocation(homes):
    from codex_auto.history_tx import evict

    image_fixture(homes)
    item = planned(homes)[0][0]
    path = item[0].db
    wal = path.with_name(path.name + "-wal")
    with closing(sqlite3.connect(path)) as reader:
        assert reader.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        reader.execute("BEGIN")
        assert reader.execute("SELECT count(*) FROM thread_items").fetchone() == (1,)
        before = sum(p.stat().st_blocks * 512 for p in (path, wal))
        compaction = evict(api, item)
        assert "WAL" in compaction["warning"]
        assert wal.stat().st_size > 0
        assert compaction["saved_bytes"] == before - sum(p.stat().st_blocks * 512 for p in (path, wal))
        assert reader.execute("SELECT count(*) FROM thread_items").fetchone() == (1,)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT count(*) FROM thread_items").fetchone() == (0,)
        assert db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0


def test_batch_compacts_once_and_rejects_an_expanded_confirmation(homes, monkeypatch, capsys):
    import shutil

    from codex_auto import history_tx as tx

    path = image_fixture(homes)
    shutil.copytree(homes[1], homes[1].with_name("older"), symlinks=True)
    managed = api.managed_session_homes()
    args = ["prune-history", "--min-mib", "0", "--hours", "0", "--json"]
    assert api.main(args) == 0
    signature = json.loads(capsys.readouterr().out)["signature"]
    another_thread(managed, path)
    assert api.main([*args, "-e", "--expected-history", signature]) == 2
    assert len(space.inventory(api, managed)[0]) == 8
    capsys.readouterr()
    real = tx._writable
    sql = []

    def trace(path):
        db = real(path)
        db.set_trace_callback(sql.append)
        return db

    monkeypatch.setattr(tx, "_writable", trace)
    assert api.main(args) == 0
    signature = json.loads(capsys.readouterr().out)["signature"]
    assert api.main([*args, "-e", "--expected-history", signature]) == 0
    result = json.loads(capsys.readouterr().out)
    assert len(result["targets"]) == 4 and all(t["committed"] for t in result["targets"])
    assert {entry["home"] for entry in result["compactions"]} == {"old", "older"}
    assert len(result["compactions"]) == sql.count("VACUUM") == 2
    assert api.main([*args, "-e"]) == 0
    assert json.loads(capsys.readouterr().out)["compactions"] == []
    assert sql.count("VACUUM") == 2
