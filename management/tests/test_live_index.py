import json
import sqlite3
from contextlib import closing

import pytest

from codexdeck_management.session.live_index import reconcile
from codexdeck_management.session.scope import lock_thread_writer

PARENT = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
CHILD = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"


@pytest.fixture
def shared(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CODEX_SQLITE_HOME", raising=False)
    main, peer = tmp_path / "main", tmp_path / "peer"
    main.mkdir()
    peer.mkdir()
    for name in ("sessions", "archived_sessions"):
        (main / name).mkdir()
        (peer / name).symlink_to(main / name)
    for home in (main, peer):
        with closing(sqlite3.connect(home / "state_5.sqlite")) as conn, conn:
            conn.executescript("""
                CREATE TABLE threads(
                    id TEXT PRIMARY KEY, rollout_path TEXT NOT NULL, source TEXT NOT NULL,
                    model_provider TEXT NOT NULL, created_at INTEGER DEFAULT 0,
                    updated_at INTEGER NOT NULL, updated_at_ms INTEGER, recency_at_ms INTEGER,
                    title TEXT NOT NULL, preview TEXT, archived INTEGER NOT NULL, archived_at INTEGER,
                    creator_account_id TEXT, project_id TEXT, is_pinned INTEGER DEFAULT 0,
                    name TEXT, sandbox_policy TEXT NOT NULL, approval_mode TEXT NOT NULL);
                CREATE TABLE thread_spawn_edges(
                    parent_thread_id TEXT, child_thread_id TEXT PRIMARY KEY, status TEXT);
            """)
    (peer / "config.toml").write_text('model_provider = "local"')
    return main, peer


def add(home, tid, source="cli", **meta):
    path = home / "sessions" / f"rollout-{tid}.jsonl"
    path.write_text(json.dumps({"type": "session_meta",
                                "payload": {"id": tid, "source": source, **meta}}) + "\n")
    with closing(sqlite3.connect(home / "state_5.sqlite")) as conn, conn:
        conn.execute("INSERT INTO threads(id,rollout_path,source,model_provider,updated_at,"
                     "updated_at_ms,recency_at_ms,title,preview,archived,creator_account_id,"
                     "project_id,is_pinned,name,sandbox_policy,approval_mode)"
                     " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (tid, str(path), source if isinstance(source, str) else json.dumps(source),
                      "donor", 1, 1001, 1001, "Initial", "Preview", 0, "private", "local",
                      1, "local name", "private policy", "never"))
    return path


def update(home, sql, args=()):
    with closing(sqlite3.connect(home / "state_5.sqlite")) as conn, conn:
        conn.execute(sql, args)


def row(home, tid):
    with closing(sqlite3.connect(home / "state_5.sqlite")) as conn:
        conn.row_factory = sqlite3.Row
        result = conn.execute("SELECT * FROM threads WHERE id=?", (tid,)).fetchone()
        return dict(result) if result else None


def test_live_add_update_archive_preserve_local(shared):
    main, peer = shared
    path = add(main, PARENT, forked_from_id=CHILD)
    files = {PARENT: [(path, False)]}
    assert reconcile(peer, [main, peer], files, {PARENT}) == (1, set())
    new = row(peer, PARENT)
    assert new["model_provider"] == "local"
    assert new["creator_account_id"] is new["project_id"] is new["name"] is None
    assert new["is_pinned"] == 0
    assert new["sandbox_policy"] == '{"type":"read-only"}'
    assert new["preview"] == "Preview"
    assert reconcile(peer, [main, peer], files, {PARENT}) == (0, set())
    update(peer, "UPDATE threads SET is_pinned=1,creator_account_id='target',model_provider='mine'")
    update(main, "UPDATE threads SET title='Later',updated_at_ms=1100,recency_at_ms=1120")
    assert reconcile(peer, [main, peer], files, {PARENT}) == (1, set())
    new = row(peer, PARENT)
    assert (new["title"], new["updated_at_ms"], new["recency_at_ms"]) == ("Later", 1100, 1120)
    assert (new["is_pinned"], new["creator_account_id"], new["model_provider"]) == (1, "target", "mine")
    archived = main / "archived_sessions" / path.name
    path.rename(archived)
    update(main, "UPDATE threads SET rollout_path=?,archived=1,archived_at=12", (str(archived),))
    assert reconcile(peer, [main, peer], {PARENT: [(archived, True)]}, {PARENT}) == (1, set())
    assert row(peer, PARENT)["archived_at"] == 12
    archived.rename(path)
    update(main, "UPDATE threads SET rollout_path=?,archived=0,archived_at=NULL", (str(path),))
    assert reconcile(peer, [main, peer], files, {PARENT}) == (1, set())
    assert row(peer, PARENT)["archived_at"] is None


def test_conflicts_pending_and_busy(shared):
    main, peer = shared
    path = add(main, PARENT)
    files = {PARENT: [(path, False)]}
    with lock_thread_writer(peer, PARENT):
        assert reconcile(peer, [main, peer], files, {PARENT}) == (0, {PARENT})
    assert reconcile(peer, [main, peer], files, {PARENT}) == (1, set())
    assert reconcile(peer, [main, peer], {}, {PARENT}) == (0, {PARENT})
    assert row(peer, PARENT)
    wrong = peer / "independent.jsonl"
    wrong.write_bytes(path.read_bytes())
    update(peer, "UPDATE threads SET rollout_path=?", (str(wrong),))
    assert reconcile(peer, [main, peer], files, {PARENT}) == (0, {PARENT})
    assert row(peer, PARENT)["rollout_path"] == str(wrong)
    other = main / "sessions" / f"rollout-{CHILD}.jsonl"
    other.write_text(json.dumps({"type": "session_meta", "payload": {"id": CHILD, "source": "cli"}}))
    assert reconcile(peer, [main, peer], {CHILD: [(other, False)]}, {CHILD}) == (0, {CHILD})
    assert row(peer, CHILD) is None


def test_spawn_edge_added_without_reopening(shared):
    main, peer = shared
    parent = add(main, PARENT)
    child = add(main, CHILD, {"subagent": {"thread_spawn": {"parent_thread_id": PARENT}}})
    update(main, "INSERT INTO thread_spawn_edges VALUES(?,?,?)", (PARENT, CHILD, "closed"))
    files = {PARENT: [(parent, False)], CHILD: [(child, False)]}
    assert reconcile(peer, [main, peer], files, {PARENT, CHILD}) == (2, set())
    update(main, "UPDATE thread_spawn_edges SET status='open'")
    assert reconcile(peer, [main, peer], files, {CHILD}) == (0, set())
    with closing(sqlite3.connect(peer / "state_5.sqlite")) as conn:
        assert conn.execute("SELECT status FROM thread_spawn_edges").fetchone() == ("closed",)


def test_rollout_replacement_rolls_back(shared, monkeypatch):
    from contextlib import contextmanager

    from codexdeck_management.session import live_index

    main, peer = shared
    path = add(main, PARENT)

    @contextmanager
    def replace(home, tid):
        with lock_thread_writer(home, tid):
            replacement = path.with_suffix(".new")
            replacement.write_bytes(path.read_bytes())
            replacement.replace(path)
            yield

    monkeypatch.setattr(live_index, "lock_thread_writer", replace)
    assert reconcile(peer, [main, peer], {PARENT: [(path, False)]}, {PARENT}) == (0, {PARENT})
    assert row(peer, PARENT) is None
