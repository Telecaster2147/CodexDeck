"""Home switching and ordinary list refreshes share a verified update path."""

import json
import sqlite3
from contextlib import closing
from unittest.mock import Mock

import pytest
from test_sessions import MAIN, library

from codex_auto import runner, session_sync, sync_settings
from codex_auto.quota_events import QuotaFailure
from codexdeck_management import sessions
from codexdeck_management.session import live_refresh
from codexdeck_management.session.scope import lock_thread_writer


@pytest.fixture
def pair(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_AUTO_DIR", str(tmp_path / "auto"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv("CODEX_SQLITE_HOME", raising=False)
    source, target = library(tmp_path, 2, size=1)
    for name in ("sessions", "archived_sessions"):
        (target / name).symlink_to(source / name)
    return source, target


def record(home):
    with closing(sqlite3.connect(home / "state_5.sqlite")) as db:
        return db.execute("SELECT archived,name,updated_at FROM threads WHERE id=?", (MAIN,)).fetchone()


def test_missed_events_and_no_change_fast_path(pair, monkeypatch):
    source, target = pair
    assert session_sync.refresh(target)
    assert record(target) == (0, "demo", 1)
    assert session_sync.refresh(target)
    scan = Mock(wraps=live_refresh.inventory)
    monkeypatch.setattr(live_refresh, "inventory", scan)
    assert session_sync.refresh(target)
    scan.assert_not_called()
    path = next((source / "sessions").iterdir())
    archive = source / "archived_sessions" / path.name
    path.rename(archive)
    with closing(sqlite3.connect(source / "state_5.sqlite")) as db, db:
        db.execute("UPDATE threads SET archived=1, rollout_path=?, updated_at=2", (str(archive),))
    assert session_sync.refresh(target)
    assert record(target) == (1, "demo", 2)
    with (source / "session_index.jsonl").open("a") as stream:
        stream.write(json.dumps(dict(id=MAIN, thread_name="custom", updated_at="2026-02-01T00:00:00Z")) + "\n")
    assert session_sync.refresh(target)
    assert record(target) == (1, "custom", 2)
    assert "custom" not in next((source.parent / "auto/session-sync").glob("*.json")).read_text()


def test_deferred_when_busy_or_disabled(pair):
    source, target = pair
    sync_settings.set_enabled(source.parent / "auto", False)
    assert session_sync.refresh(target)
    assert not record(target)
    with lock_thread_writer(target, MAIN):
        assert not session_sync.refresh(target, force=True)
        assert session_sync.status()["pending"] == 1
    with sessions.session_changes():
        assert not session_sync.refresh(target, force=True)
    assert not record(target)
    assert session_sync.refresh(target, force=True)
    assert record(target) == (0, "demo", 1)


def test_broadcast_and_isolation(pair, monkeypatch):
    source, target = pair
    reconcile = Mock(wraps=live_refresh.reconcile)
    monkeypatch.setattr(live_refresh, "reconcile", reconcile)
    for _ in range(6):
        session_sync.notify(source, MAIN)
    session_sync._worker.join(5)
    assert reconcile.call_count == 1
    assert record(target) == (0, "demo", 1)
    (target / "sessions").unlink()
    (target / "sessions").mkdir()
    assert session_sync.refresh(target)
    assert reconcile.call_count == 1


@pytest.mark.parametrize("strict", [False, True])
def test_both_preparations_see_the_thread_before_read(pair, monkeypatch, strict):
    source, target = pair
    monkeypatch.setattr(runner, "sync_project_trust", Mock())
    monkeypatch.setattr(runner, "_ensure_resume", lambda *_: record(target) == (0, "demo", 1))
    monkeypatch.setattr(runner, "_sync_resume_goal", Mock(return_value=True))
    assert runner._prepare_resume("fixture", target, QuotaFailure(MAIN, source, None), strict=strict)


def test_duplicate_or_missing_rollout_never_propagates_deletion(pair):
    source, target = pair
    assert session_sync.refresh(target)
    path = next((source / "sessions").iterdir())
    duplicate = source / "archived_sessions" / path.name
    duplicate.write_bytes(path.read_bytes())
    assert not session_sync.refresh(target)
    assert session_sync.status()["conflicts"] == 1
    duplicate.unlink()
    path.unlink()
    session_sync.refresh(target)
    assert record(target) == (0, "demo", 1)


def test_confirmed_deletion_only_filters_stale_picker_result(pair):
    from codex_auto.lifecycle import SessionLifecycle
    from codexdeck_management.session.live_deleted import confirm

    source, target = pair
    assert session_sync.refresh(target)
    path = next((source / "sessions").iterdir())
    old = path.read_bytes()
    path.unlink()
    confirm(source, {MAIN})
    assert session_sync.hidden(target) == set()
    with closing(sqlite3.connect(source / "state_5.sqlite")) as db, db:
        db.execute("DELETE FROM threads WHERE id=?", (MAIN,))
    confirm(source, {MAIN})
    observer = SessionLifecycle(target)
    request = {"method": "thread/list", "params": {}, "id": 1}
    observer.before_request(request)
    observer.request(request)
    reply = {"id": 1, "result": {"data": [{"id": MAIN}, {"id": "other"}], "nextCursor": "abc"}}
    assert observer.filter_list(reply)
    assert reply["result"] == {"data": [{"id": "other"}], "nextCursor": "abc"}
    assert record(target)
    path.write_bytes(old)
    assert not session_sync.hidden(target)


def test_background_retry_survives_a_quiet_target_checkpoint(pair):
    source, target = pair
    for _ in range(3):
        assert session_sync.refresh(target)
    with closing(sqlite3.connect(source / "state_5.sqlite")) as db, db:
        db.execute("UPDATE threads SET updated_at=23")
    with lock_thread_writer(target, MAIN):
        assert not session_sync._sync(source, {MAIN}, broadcast=True)
    assert session_sync.status()["pending"] == 1
    assert session_sync.refresh(source, thread_id=MAIN)
    assert session_sync.status()["pending"] == 1
    assert session_sync.refresh(target)
    assert record(target)[2] == 23
    assert session_sync.status()["pending"] == 0


def test_picker_scopes_each_page_to_the_verified_library(pair, tmp_path):
    from codex_auto.lifecycle import SessionLifecycle

    source, target = pair
    bridge = SessionLifecycle(target)
    params = {"currentAccountOnly": True, "cursor": "opaque", "sourceKinds": ["cli", "vscode"],
              "cwd": "/work", "searchTerm": "demo", "limit": 7, "sortKey": "updated_at"}
    message = {"id": 1, "method": "thread/list", "params": dict(params)}
    assert bridge.prepare_list(message)
    assert message["params"] == {**params, "currentAccountOnly": False}
    other = {"id": 2, "method": "thread/list", "params": {**params, "archived": True}}
    assert bridge.prepare_list(other)
    active = source / "sessions" / f"rollout-{MAIN}.jsonl"
    archived = source / "archived_sessions" / f"rollout-{MAIN}.jsonl"
    archived.write_bytes(active.read_bytes())
    outside = tmp_path / active.name
    outside.write_bytes(active.read_bytes())
    link = active.with_name("rollout-link.jsonl")
    link.symlink_to(outside)
    rows = [{"id": MAIN, "path": str(p)} for p in (active, archived, outside, link)]
    rows.extend([{"id": "wrong", "path": str(active)}, {"id": MAIN}])
    for key, expected in ((2, rows[1]), (1, rows[0])):
        reply = {"id": key, "result": {"data": rows, "nextCursor": "next"}}
        assert bridge.filter_list(reply)
        assert reply["result"] == {"data": [expected], "nextCursor": "next"}
    assert not bridge.filter_list({"id": 1, "result": {"data": rows}})


def test_picker_preserves_native_scope_outside_shared_lists(pair, tmp_path):
    from codex_auto.lifecycle import SessionLifecycle

    source, target = pair
    bridge = SessionLifecycle(target)
    params = {"currentAccountOnly": True, "sourceKinds": ["cli", "vscode"]}

    def unchanged(method="thread/list", **changes):
        request = {"id": 9, "method": method, "params": {**params, **changes}}
        assert not bridge.prepare_list(request)
        assert request["params"] == {**params, **changes}

    unchanged("thread/resume")
    unchanged("thread/read")
    unchanged(sourceKinds=["subAgent"])
    unchanged(sourceKinds=[])
    unchanged(currentAccountOnly=False)
    unchanged(archived="false")
    sync_settings.set_enabled(tmp_path / "auto", False)
    unchanged()
    sync_settings.set_enabled(tmp_path / "auto", True)
    (target / "archived_sessions").unlink()
    (target / "archived_sessions").mkdir()
    unchanged()
    bridge = SessionLifecycle(source)
    unchanged()


def test_picker_rechecks_sharing_before_returning_results(pair):
    from codex_auto.lifecycle import SessionLifecycle

    source, target = pair
    bridge = SessionLifecycle(target)
    params = {"currentAccountOnly": True, "sourceKinds": ["cli"]}
    assert bridge.prepare_list({"id": 4, "method": "thread/list", "params": params})
    (target / "sessions").unlink()
    row = {"id": MAIN, "path": str(source / "sessions" / f"rollout-{MAIN}.jsonl")}
    reply = {"id": 4, "result": {"data": [row]}}
    assert bridge.filter_list(reply)
    assert not reply["result"]["data"]


def test_full_refresh_reaps_only_unreferenced_retries_across_peers(pair, tmp_path):
    from codexdeck_management.session.live_pending import Receipts

    source, target = pair
    stale, busy, conflict = (f"00000000-0000-7000-8000-{i:012d}" for i in range(3))
    directory = tmp_path / "auto"
    assert session_sync.refresh(source)
    assert session_sync.refresh(source)
    jobs = Receipts(directory, [source, target])
    jobs.result(target, None, {stale, busy}, {conflict})
    jobs.save()
    with lock_thread_writer(source, busy):
        assert session_sync.refresh(source)
        assert Receipts(directory, [source, target]).pending(target) == {busy, conflict}
    assert session_sync.refresh(source)
    assert Receipts(directory, [source, target]).pending(target) == {conflict}
    assert session_sync.status()["conflicts"] == 1
    assert record(source) and not record(target)


def test_delayed_rollout_keeps_index_and_retries_without_counting_transient_ids(pair):
    source, target = pair
    transient = "00000000-0000-7000-8000-000000000005"
    assert not session_sync._sync(source, {transient}, broadcast=True)
    assert session_sync.status()["pending"] == 0
    path = next((source / "sessions").iterdir())
    data = path.read_bytes()
    path.unlink()
    assert not session_sync._sync(source, {MAIN}, broadcast=True)
    assert session_sync.status()["pending"] == 1
    assert not session_sync.refresh(target)
    assert session_sync.status()["pending"] == 1
    assert record(source) and not record(target)
    path.write_bytes(data)
    assert session_sync.refresh(target)
    assert session_sync.status()["pending"] == 0 and record(target)


def test_preserve_named_threads_and_other_libraries(pair, tmp_path):
    from codexdeck_management.session.live_pending import Receipts

    source, target = pair
    other = tmp_path / "separate"
    other.mkdir()
    named = "00000000-0000-7000-8000-000000000006"
    orphan = "00000000-0000-7000-8000-000000000007"
    with (source / "session_index.jsonl").open("a") as stream:
        stream.write(json.dumps(dict(id=named, thread_name="demo", updated_at="2026-02-01T00:00:00Z")) + "\n")
    directory = tmp_path / "auto"
    jobs = Receipts(directory, [source, target, other])
    jobs.result(target, None, {orphan, named}, set())
    jobs.result(other, None, {orphan}, set())
    jobs.save()
    assert not session_sync.refresh(target)
    saved = Receipts(directory, [source, target, other])
    assert saved.pending(target) == {named}
    assert saved.pending(other) == {orphan}


def test_peer_retry_for_known_file_keeps_local_fast_path(pair, tmp_path, monkeypatch):
    from codexdeck_management.session.live_pending import Receipts

    source, target = pair
    assert session_sync.refresh(source)
    assert session_sync.refresh(source)
    jobs = Receipts(tmp_path / "auto", pair)
    jobs.result(target, None, {MAIN}, set())
    jobs.save()
    scan = Mock(wraps=live_refresh.inventory)
    monkeypatch.setattr(live_refresh, "inventory", scan)
    assert session_sync.refresh(source)
    scan.assert_not_called()
    assert session_sync.status()["pending"] == 1
    assert session_sync.refresh(target)
    assert session_sync.status()["pending"] == 0


@pytest.mark.parametrize("with_status", [True, False])
def test_missing_rollouts_keep_both_ends_of_spawn_link(pair, tmp_path, with_status):
    from codexdeck_management.session.live_pending import Receipts

    source, target = pair
    parent, child = (f"00000000-0000-7000-8000-{n:012d}" for n in (8, 9))
    with closing(sqlite3.connect(source / "state_5.sqlite")) as db, db:
        if with_status:
            db.execute("ALTER TABLE thread_spawn_edges ADD COLUMN status TEXT DEFAULT 'pending'")
        db.execute("INSERT INTO thread_spawn_edges(parent_thread_id,child_thread_id) VALUES (?,?)",
                   (parent, child))
    assert not session_sync._sync(source, {parent, child}, broadcast=True)
    assert Receipts(tmp_path / "auto", pair).pending(target) == {parent, child}
    assert not session_sync.refresh(target)
    assert session_sync.status()["pending"] == 2
    with closing(sqlite3.connect(source / "state_5.sqlite")) as db, db:
        db.execute("DELETE FROM thread_spawn_edges WHERE parent_thread_id=?", (parent,))
    assert session_sync.refresh(target)
    assert session_sync.status()["pending"] == 0
