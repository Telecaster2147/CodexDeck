import json
import sqlite3
from contextlib import closing
from unittest.mock import Mock

import pytest
from test_sessions import CHILD, MAIN, OLD, library

from codexdeck_management import home_alignment, sessions


@pytest.mark.parametrize("change", ["none", "append", "replace"])
def test_new_library_is_local_and_peers_remain_unchanged(tmp_path, monkeypatch, change):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CODEX_SQLITE_HOME", raising=False)
    main, peer, independent = library(tmp_path, 3)
    for folder in sessions.SHARED_SESSION_DIRS:
        (peer / folder).symlink_to(main / folder)
    path = next((main / "sessions").glob(f"*{CHILD}*"))
    meta = json.loads(path.read_text())
    meta["payload"]["source"] = {"subagent": {"thread_spawn": {"parent_thread_id": MAIN}}}
    path.write_text(json.dumps(meta))
    for home in (main, peer):
        with closing(sqlite3.connect(home / "state_5.sqlite")) as db, db:
            db.execute("ALTER TABLE thread_spawn_edges ADD COLUMN status TEXT DEFAULT 'closed'")
            db.execute("ALTER TABLE threads ADD COLUMN creator_account_id TEXT DEFAULT 'private'")
    # A local rename supersedes the original name. Two unrelated first
    # titles alone cannot establish intent.
    (peer / "session_index.jsonl").write_text((main / "session_index.jsonl").read_text() + json.dumps(dict(
        id=MAIN, thread_name="latest", updated_at="2030-04-05T00:00:00Z", extra="private")))
    (independent / "session_index.jsonl").write_text(json.dumps(dict(
        id=MAIN, thread_name="unrelated", updated_at="2031-04-05T00:00:00Z")))
    target = tmp_path / "staging"
    target.mkdir()
    (target / "config.toml").write_text('model_provider = "local"')

    def bootstrap(home, binary, catalog, missing):
        assert not missing
        if change == "append":
            with path.open("ab") as stream:
                stream.write(b'\n{"type":"event_msg","payload":{}}\n')
        if change == "replace":
            replacement = path.with_suffix(".replacement")
            replacement.write_bytes(path.read_bytes())
            replacement.replace(path)
        with closing(sqlite3.connect(home / "state_5.sqlite")) as db, db:
            db.execute("CREATE TABLE threads(id PRIMARY KEY,rollout_path,archived,model_provider,"
                       "thread_source,name,creator_account_id,creator_user_id)")
            db.execute("CREATE TABLE thread_spawn_edges(parent_thread_id,child_thread_id PRIMARY KEY,status)")
        with closing(sqlite3.connect(home / "goals_1.sqlite")) as db, db:
            db.execute("CREATE TABLE thread_goals(thread_id PRIMARY KEY,goal_id,objective,status,"
                       "token_budget,tokens_used,time_used_seconds,created_at_ms,updated_at_ms)")
            db.execute("CREATE TABLE thread_goal_continuation_deferrals(thread_id)")
    monkeypatch.setattr(home_alignment, "_bootstrap", bootstrap)
    monkeypatch.setattr(sessions, "require_idle_homes", Mock(side_effect=AssertionError))
    before = {p: p.read_bytes() for home in (main, peer) for p in home.rglob("*") if p.is_file()}
    if change == "replace":
        with pytest.raises(ValueError, match="替换"):
            home_alignment.initialize(target, main, None)
        return
    # A second Home keeps an uncommitted write transaction during creation.
    with closing(sqlite3.connect(peer / "state_5.sqlite")) as writer:
        writer.execute("UPDATE threads SET name='uncommitted'")
        home_alignment.initialize(target, main, None)
        writer.rollback()
    if change == "append":
        assert path.read_bytes().startswith(before.pop(path))
    rows, edges = sessions.spawn_index_rows(target / "state_5.sqlite")
    assert set(rows) == {MAIN, CHILD, OLD}
    assert rows[OLD]["archived"] and rows[MAIN]["name"] == "latest"
    assert all(row["model_provider"] == "local" and row["creator_account_id"] is None for row in rows.values())
    assert edges[CHILD] == (MAIN, "closed")
    assert sessions.read_goals(target)[MAIN][0][2] == peer.name
    assert "private" not in (target / "session_index.jsonl").read_text()
    assert not sessions.find_history_dbs(target)
    assert all(p.read_bytes() == content for p, content in before.items())
