"""Only current, confirmed native deletions may hide stale replica rows."""

import json
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest
from test_session_sync import pair as pair
from test_session_sync import record
from test_sessions import MAIN

from codex_auto import session_sync, sync_settings
from codex_auto.lifecycle import SessionLifecycle


@pytest.fixture
def missing(pair):
    source, target = pair
    assert session_sync.refresh(target)
    original = record(target)
    assert original
    path = next((source / "sessions").iterdir())
    content = path.read_bytes()
    path.unlink()
    yield source, target, path, content
    assert record(target) == original


def remove_row(source, delay=0):
    with closing(sqlite3.connect(source / "state_5.sqlite")) as db, db:
        row = db.execute("SELECT * FROM threads WHERE id=?", (MAIN,)).fetchone()
        assert row
        db.execute("DELETE FROM threads WHERE id=?", (MAIN,))
        if delay:
            time.sleep(delay)
    return row


def await_hidden(target):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if MAIN in session_sync.hidden(target):
            return
        time.sleep(0.03)
    pytest.fail("Native deletion was not confirmed after source commit")


@pytest.mark.parametrize("delay", [0.1, 0.3])
def test_deleted_before_source_commit(missing, delay):
    source, target, _, _ = missing
    with ThreadPoolExecutor(max_workers=1) as pool:
        session_sync.deleted(source, MAIN)
        commit = pool.submit(remove_row, source, delay)
        await_hidden(target)
        assert record(source) is None
        commit.result()


def test_replaced_source_does_not_inherit_a_queued_delete(missing):
    from codexdeck_management.session import live_deleted

    source, target, *_ = missing
    remove_row(source)
    token = live_deleted.source_key(source)
    db = source / "state_5.sqlite"
    backup = source / "replaced"
    db.rename(backup)
    db.write_bytes(backup.read_bytes())
    assert not live_deleted.confirm(source, {MAIN}, token)
    assert not session_sync.hidden(target)


@pytest.fixture
def confirmed(missing):
    source, target, path, content = missing
    row = remove_row(source)
    session_sync.deleted(source, MAIN)
    await_hidden(target)
    return source, target, path, content, row


def test_restored_rollout_permanently_revokes_deletion(confirmed):
    _, target, path, content, _ = confirmed
    path.write_bytes(content)
    assert MAIN not in session_sync.hidden(target)
    path.unlink()
    assert MAIN not in session_sync.hidden(target)


def test_restored_source_row_alone_revokes_deletion(confirmed):
    source, target, _, _, row = confirmed
    with closing(sqlite3.connect(source / "state_5.sqlite")) as db, db:
        db.execute("INSERT INTO threads VALUES(?,?,?,?,?,?,?,?)", row)
    assert MAIN not in session_sync.hidden(target)
    remove_row(source)
    assert MAIN not in session_sync.hidden(target)


def test_sync_observing_restored_file_cancels_even_a_repeated_notification(confirmed):
    from codexdeck_management.session.live_deleted import confirm

    source, target, path, content, _ = confirmed
    path.write_bytes(content)
    assert session_sync.refresh(target)
    path.unlink()
    confirm(source, {MAIN})
    assert MAIN not in session_sync.hidden(target)


def test_changed_source_invalidates_existing_confirmation(confirmed):
    source, target, *_ = confirmed
    db = source / "state_5.sqlite"
    backup = source / "backup"
    db.rename(backup)
    db.write_bytes(backup.read_bytes())
    assert not session_sync.hidden(target)
    backup.replace(db)
    assert not session_sync.hidden(target)


def test_legacy_expired_or_untrusted_marks_cannot_hide_rows(confirmed):
    from codexdeck_management.session import live_deleted

    source, target, *_ = confirmed
    path = live_deleted._path(source)
    content = path.read_text()
    assert str(source) not in content and "demo" not in content
    assert path.stat().st_mode & 0o077 == 0
    key, stamp = json.loads(content)[MAIN]
    for data in ([MAIN], {MAIN: [key, 0]}, {MAIN: [key, stamp + 3600]}, {MAIN: None}):
        path.write_text(json.dumps(data))
        assert not session_sync.hidden(target)


def test_busy_source_is_not_proof_of_deletion_or_restoration(confirmed):
    source, target, *_ = confirmed
    with closing(sqlite3.connect(source / "state_5.sqlite")) as db:
        db.execute("BEGIN EXCLUSIVE")
        assert not session_sync.hidden(target)
    assert MAIN in session_sync.hidden(target)


@pytest.mark.parametrize("in_flight", [False, True])
def test_disabled_sync_drops_cached_filter_on_next_page(confirmed, in_flight):
    source, target, *_ = confirmed
    observer = SessionLifecycle(target)

    def request_page(number, params):
        request = {"method": "thread/list", "id": number, "params": params}
        observer.before_request(request)
        observer.prepare_list(request)
        observer.request(request)
        assert params.get("cursor") == (None if number == 1 else "opaque")

    request_page(1, {})
    first = {"id": 1, "result": {"data": [{"id": MAIN}], "nextCursor": "opaque"}}
    assert observer.filter_list(first)
    assert first["result"] == {"data": [], "nextCursor": "opaque"}
    if in_flight:
        request_page(2, {"cursor": "opaque"})
    sync_settings.set_enabled(source.parent / "auto", False)
    if not in_flight:
        request_page(2, {"cursor": "opaque"})
    second = {"id": 2, "result": {"data": [{"id": MAIN}], "nextCursor": "later"}}
    observer.filter_list(second)
    assert second["result"] == {"data": [{"id": MAIN}], "nextCursor": "later"}


@pytest.mark.parametrize("shared", [False, True])
def test_same_path_replacement_during_pagination_never_reuses_scope(confirmed, shared):
    source, target, path, content, _ = confirmed
    observer = SessionLifecycle(target)
    params = {"cursor": "token", "currentAccountOnly": shared, "sourceKinds": ["cli"]}
    request = {"method": "thread/list", "id": 3, "params": params}
    observer.before_request(request)
    assert observer.prepare_list(request) == shared
    observer.request(request)
    path.parent.rename(source / "old")
    path.parent.mkdir()
    path.write_bytes(content)
    row = {"id": MAIN, "path": str(path)}
    reply = {"id": 3, "result": {"data": [row], "nextCursor": "safe"}}
    observer.filter_list(reply)
    assert reply["result"] == {"data": [] if shared else [row], "nextCursor": "safe"}


def test_picker_rechecks_restoration_after_a_request(confirmed):
    _, target, path, content, _ = confirmed
    observer = SessionLifecycle(target)
    request = {"method": "thread/list", "id": 6, "params": {"cursor": "opaque"}}
    observer.before_request(request)
    observer.request(request)
    path.write_bytes(content)
    reply = {"id": 6, "result": {"data": [{"id": MAIN}]}}
    assert not observer.filter_list(reply)
    path.unlink()
    assert MAIN not in session_sync.hidden(target)


def begin_delete(home):
    bridge = SessionLifecycle(home)
    request = {"id": 9, "method": "thread/delete", "params": {"threadId": MAIN}}
    bridge.before_request(request)
    bridge.request(request)
    return bridge


def test_new_direct_delete_after_a_restore_may_confirm_again(confirmed):
    source, target, path, content, _ = confirmed
    path.write_bytes(content)
    assert session_sync.refresh(source)
    assert not session_sync.hidden(target)
    bridge = begin_delete(source)
    path.unlink()
    remove_row(source)
    bridge.receive({"id": 9, "result": {}})
    await_hidden(target)


@pytest.mark.parametrize("ack", [
    {"result": {"deleted": False}}, {"error": {"code": -1}}, {"result": {"unknown": True}},
    {"result": {"deleted": 1}}, {"result": None},
])
def test_only_confirmed_delete_responses_schedule_checks(missing, monkeypatch, ack):
    source, *_ = missing
    bridge = begin_delete(source)
    monkeypatch.setattr(session_sync, "_queue", lambda *a, **kw: pytest.fail("unexpected confirmation"))
    bridge.receive({"id": 9, **ack})


@pytest.mark.parametrize("changed", ["disabled", "replaced"])
def test_request_scope_must_match_before_confirmation(missing, changed, monkeypatch):
    source, *_ = missing
    if changed == "disabled":
        sync_settings.set_enabled(source.parent / "auto", False)
    bridge = begin_delete(source)
    if changed == "replaced":
        db = source / "state_5.sqlite"
        backup = source / "backup"
        db.rename(backup)
        db.write_bytes(backup.read_bytes())
    else:
        sync_settings.set_enabled(source.parent / "auto", True)
    monkeypatch.setattr(session_sync, "_queue", lambda *a, **kw: pytest.fail("unexpected confirmation"))
    bridge.receive({"id": 9, "result": {}})


@pytest.mark.parametrize("peer", [0, 1])
def test_active_writer_defers_confirmation_and_visibility(missing, peer):
    from codexdeck_management.session.live_deleted import confirm
    from codexdeck_management.session.scope import lock_thread_writer

    source, target, *_ = missing
    remove_row(source)
    with lock_thread_writer(missing[peer], MAIN):
        assert confirm(source, {MAIN}) == {MAIN}
    assert not session_sync.hidden(target)
    assert not confirm(source, {MAIN})
    with lock_thread_writer(missing[peer], MAIN):
        assert not session_sync.hidden(target)
    assert MAIN in session_sync.hidden(target)


def test_older_windows_cannot_overwrite_current_visibility(missing):
    from codexdeck_management.session.catalog import library_key
    from codexdeck_management.session.guards import digest
    from codexdeck_management.session.live_deleted import confirm

    source, target, *_ = missing
    directory = source.parent / "auto/session-sync"
    legacy = directory / (digest(library_key(source)) + ".deleted.json")
    legacy.write_text(json.dumps([MAIN]))
    remove_row(source)
    assert not session_sync.hidden(target)
    assert not confirm(source, {MAIN})
    assert json.loads(legacy.read_text()) == [MAIN]
    legacy.write_text("[]")
    assert MAIN in session_sync.hidden(target)
