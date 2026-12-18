import asyncio
import json
import os
import sqlite3
import time
from contextlib import closing
from uuid import UUID

import pytest
from test_sessions import library

from codexdeck_management import sessions
from codexdeck_management.session import empty as sessions_empty
from codexdeck_management.session import scope as sessions_scope

EMPTY = str(UUID(int=100 << 105))


@pytest.mark.parametrize("table", [
    "thread_items", "thread_turns", "thread_realtime_items", "thread_goals",
    "thread_goal_continuation_deferrals", "thread_attachments", "thread_read_receipts",
])
def test_records_outside_the_thread_index_are_protected(tmp_path, table):
    kind = "goals" if "goal" in table else "thread_history"
    with closing(sqlite3.connect(tmp_path / f"{kind}_1.sqlite")) as db, db:
        db.execute(f"CREATE TABLE {table}(thread_id TEXT)")
        db.execute(f"INSERT INTO {table} VALUES(?)", (EMPTY,))
    assert EMPTY in sessions_empty.local_evidence(tmp_path, {EMPTY})


def test_metadata_cursor_alone_does_not_count_as_history(tmp_path):
    db_path = tmp_path / "thread_history_1.sqlite"
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("CREATE TABLE thread_history_projection_state(thread_id, next_rollout_ordinal)")
        db.execute("INSERT INTO thread_history_projection_state VALUES(?, 1)", (EMPTY,))
    assert not sessions_empty.local_evidence(tmp_path, {EMPTY})
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("UPDATE thread_history_projection_state SET next_rollout_ordinal=2")
    assert EMPTY in sessions_empty.local_evidence(tmp_path, {EMPTY})


def test_alias_and_clear_marker_protect_unnamed_threads(tmp_path):
    path = tmp_path / "session_index.jsonl"
    path.write_text(json.dumps({"id": EMPTY, "thread_name": "saved"}))
    assert EMPTY in sessions_empty.local_evidence(tmp_path, {EMPTY})
    path.unlink()
    markers = tmp_path / "sessions/.codex-auto-goal-clears"
    markers.mkdir(parents=True)
    (markers / EMPTY).touch()
    assert EMPTY in sessions_empty.local_evidence(tmp_path, {EMPTY})


@pytest.fixture
def pair(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / ".codex"))
    monkeypatch.delenv("CODEX_SQLITE_HOME", raising=False)
    monkeypatch.setattr(sessions_scope, "scan_codex_homes", lambda homes: {home: [] for home in homes})
    first, second = library(tmp_path, 2)
    for name in ("sessions", "archived_sessions"):
        (second / name).symlink_to(first / name)
    path = first / "sessions" / f"rollout-{EMPTY}.jsonl"
    data = {"type": "session_meta", "payload": {
        "id": EMPTY, "thread_source": "user", "source": "vscode", "timestamp": "2020-01-01T00:00:00Z",
    }}
    path.write_text(json.dumps(data) + "\n")
    old = time.time() - 90000
    os.utime(path, (old, old))
    for home in (first, second):
        with closing(sqlite3.connect(home / "state_5.sqlite")) as db, db:
            db.execute("INSERT INTO threads VALUES(?,?,?,?,?,?,?,?)",
                       (EMPTY, str(path), int(old), "vscode", "user", 0, "openai", None))
    return first, second, path


def classified(pair):
    homes = pair[:2]
    catalogs = sessions.session_catalogs(homes)
    libs = sessions.read_libraries(homes, catalogs)
    sessions_empty.classify(homes, catalogs, libs)
    return [row for lib in libs.values() for row in lib[1] if row.id == EMPTY]


def test_only_one_metadata_line_is_empty_and_fresh_threads_are_protected(pair):
    assert [(row.category, row.protected) for row in classified(pair)] == [("empty", False)] * 2
    pair[2].touch()
    assert all(r.category == "empty" and r.protected for r in classified(pair))
    with pair[2].open("a") as stream:
        stream.write('{"type":"response_item"}\n')
    assert all(r.category == "main" for r in classified(pair))


def test_peer_alias_or_unindexed_child_keeps_the_parent_visible(pair):
    _, other, path = pair
    index = other / "session_index.jsonl"
    index.write_text(json.dumps({"id": EMPTY, "thread_name": "saved"}))
    assert all(r.category == "main" for r in classified(pair))
    index.unlink()
    child = str(UUID(int=400))
    (path.parent / f"rollout-{child}.jsonl").write_text(json.dumps({
        "type": "session_meta", "payload": {"id": child, "source": {
            "subagent": {"thread_spawn": {"parent_thread_id": EMPTY}}}},
    }))
    assert all(r.category == "main" for r in classified(pair))


@pytest.mark.parametrize("scope", [[], ["--all-homes"]])
def test_empty_is_an_exclusive_cli_view(pair, capsys, scope):
    for opts in ([], ["--main"], ["--all"], ["--category", "main"]):
        for output in ([], ["--json"]):
            assert sessions.main(["list", *scope, *opts, *output]) == 0
            raw = capsys.readouterr().out
            assert EMPTY[:12] not in raw
            if output:
                data = json.loads(raw)
                if scope:
                    assert data["unique_rollouts"] == 3
                    data = data["homes"][0]
                assert data["total"] == 3
                assert data["summary"]["main"]["count"] == 1
                assert "empty" not in data["summary"]
    assert sessions.main(["list", *scope, "--category", "empty", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    if scope:
        assert data["unique_rollouts"] == 1
    for home in data.get("homes", [data]):
        assert home["total"] == 1
        assert set(home["summary"]) == {"empty"}
        assert [r["id"] for r in home["sessions"]] == [EMPTY]
        assert home["sessions"][0]["category"] == "empty"
    with pytest.raises(SystemExit):
        sessions.parse_command(["list", "--category", "empty", "--all"])


def test_only_explicit_empty_prune_removes_shared_indexes_and_cursor(pair, capsys):
    first, second, path = pair
    for home in (first, second):
        with closing(sqlite3.connect(home / "thread_history_1.sqlite")) as db, db:
            db.execute("CREATE TABLE thread_history_projection_state(thread_id, next_rollout_ordinal)")
            db.execute("INSERT INTO thread_history_projection_state VALUES(?, 1)", (EMPTY,))
    assert sessions.main(["prune", "--json"]) == 0
    assert EMPTY not in capsys.readouterr().out
    assert sessions.main(["prune-empty", "--json"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["target_count"] == 1 and plan["targets"][0]["id"] == EMPTY
    assert path.is_file() and not (first / "thread-writer-locks").exists()
    assert sessions.main(["prune-empty", "-e", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["deleted"] == 1
    assert not path.exists()
    for home in (first, second):
        with closing(sqlite3.connect(home / "state_5.sqlite")) as db:
            assert not db.execute("SELECT id FROM threads WHERE id=?", (EMPTY,)).fetchall()
            assert db.execute("SELECT count(*) FROM threads").fetchone()[0] >= 2
        with closing(sqlite3.connect(home / "thread_history_1.sqlite")) as db:
            assert not db.execute("SELECT * FROM thread_history_projection_state").fetchall()
    assert sessions.main(["prune-empty", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["target_count"] == 0


def test_new_or_busy_or_changed_thread_cannot_be_pruned(pair, monkeypatch, capsys):
    first, second, path = pair
    with sessions.lock_thread_writer(second, EMPTY):
        assert sessions.main(["prune-empty", "-e"]) == 2
    assert path.exists()
    with monkeypatch.context() as patch:
        patch.setattr(sessions_scope, "scan_codex_homes", lambda _: {second: [(10, "client")]})
        assert sessions.main(["prune-empty", "-e"]) == 2
    assert path.exists()
    args = sessions.parse_command(["prune-empty", "-e"])
    _, _, targets = sessions_empty.plan(args)
    path.touch()
    with pytest.raises(RuntimeError, match="已变化"):
        sessions_empty.execute(args, targets)
    capsys.readouterr()
    assert sessions.main(["prune-empty", "--json"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["target_count"] == 0 and EMPTY in plan["skipped_shared"]
    assert path.is_file()


def test_maintenance_only_cleans_approved_ids_and_rechecks_content(pair):
    from codexdeck_management import maintenance_backend as backend

    _, _, path = pair
    step = {"op": "prune-empty", "targets": [EMPTY]}
    with pytest.raises(ValueError, match="选择空会话"):
        backend.command({"op": "prune-empty", "targets": []})
    other = {"op": "prune-empty", "targets": [str(UUID(int=999))]}
    assert backend.preview([other])[0]["estimate"]["target_count"] == 0
    plans = backend.preview([step])
    assert plans[0]["estimate"]["target_count"] == 1
    path.touch()
    with pytest.raises(RuntimeError, match="已变化"):
        backend.execute(plans)
    assert path.exists()
    old = time.time() - 90000
    os.utime(path, (old, old))
    result = backend.execute(backend.preview([step]))
    assert result[0]["state"] == "已完成", result
    assert not path.exists()


def test_library_separates_empty_from_all_and_clears_selection(pair, monkeypatch, tmp_path):
    from test_library import LibraryHarness
    from textual.widgets import Button, Select, Static

    from codexdeck_management import library, tasks

    monkeypatch.setattr(tasks, "AUTO_DIR", tmp_path / "auto")
    plans = []
    monkeypatch.setattr(library, "present_plans", lambda widget, steps, *a, **kw: plans.extend(steps))

    async def check():
        app = LibraryHarness()
        async with app.run_test(size=(110, 34)) as pilot:
            page = app.query_one(library.LibraryPage)
            page._loaded(library.library_data.read_library())
            await pilot.pause()
            select = page.query_one("#library-category", Select)
            assert len(page._visible) == 2
            assert EMPTY not in {r.thread for r in page._visible.values()}
            select.value = "empty"
            await pilot.pause()
            assert [r.thread for r in page._visible.values()] == [EMPTY]
            assert page.query_one("#empty-preview", Button).display
            assert not page.query_one("#library-actions").display
            page._open_detail(page._current)
            await pilot.pause(.2)
            assert EMPTY in str(page.query_one("#library-detail", Static).content)
            await pilot.click("#library-select-all")
            await pilot.click("#empty-preview")
            assert plans == [{"op": "prune-empty", "home": None, "targets": [EMPTY]}]
            select.value = "all"
            await pilot.pause()
            assert not page._checked
            # The 150 ms wide-screen preview may already have populated the new row.
            assert page._details is None or page._details == page._current
            assert page._current is not None and page._current.thread != EMPTY
            await pilot.pause(0.3)
            assert page._details == page._current
            assert len(page._visible) == 3
            assert not page.query_one("#empty-preview", Button).display
            assert EMPTY not in str(page.query_one("#library-detail", Static).content)
            await pilot.click("#library-select-all")
            assert EMPTY not in {page._visible[k].thread for k in page._checked}

    asyncio.run(check())


@pytest.mark.parametrize("field", ["is_pinned", "tokens_used", "has_user_event", "first_user_message"])
def test_evidence_in_a_single_peer_protects_all_indexes(pair, field):
    _, peer, _ = pair
    with closing(sqlite3.connect(peer / "state_5.sqlite")) as db, db:
        db.execute(f"ALTER TABLE threads ADD COLUMN {field}")
        db.execute(f"UPDATE threads SET {field}=1 WHERE id=?", (EMPTY,))
    assert all(row.category == "main" for row in classified(pair))


@pytest.mark.parametrize("evidence", ["fork", "goal", "spawn", "history", "path", "duplicate"])
def test_peer_evidence_blocks_shared_removal_even_without_local_messages(pair, evidence, capsys):
    _, peer, path = pair
    if evidence == "fork":
        child = str(UUID(int=310))
        (path.parent / f"rollout-{child}.jsonl").write_text(json.dumps({
            "type": "session_meta", "payload": {"id": child, "forked_from_id": EMPTY},
        }))
    if evidence == "goal":
        with closing(sqlite3.connect(peer / "goals_1.sqlite")) as db, db:
            db.execute("INSERT INTO thread_goals(thread_id, status) VALUES(?, 'paused')", (EMPTY,))
    if evidence == "history":
        with closing(sqlite3.connect(peer / "state_5.sqlite")) as db, db:
            db.execute("DELETE FROM threads WHERE id=?", (EMPTY,))
        with closing(sqlite3.connect(peer / "thread_history_1.sqlite")) as db, db:
            db.execute("CREATE TABLE thread_items(thread_id)")
            db.execute("INSERT INTO thread_items VALUES(?)", (EMPTY,))
    if evidence == "spawn":
        with closing(sqlite3.connect(peer / "state_5.sqlite")) as db, db:
            db.execute("INSERT INTO thread_spawn_edges VALUES(?, 'unknown-child')", (EMPTY,))
    if evidence == "path":
        with closing(sqlite3.connect(peer / "state_5.sqlite")) as db, db:
            db.execute("UPDATE threads SET rollout_path='other' WHERE id=?", (EMPTY,))
    if evidence == "duplicate":
        (path.parent / f"rollout-other-{EMPTY}.jsonl").write_bytes(path.read_bytes())
    assert sessions.main(["prune-empty", "-e", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["deleted"] == 0
    assert path.exists()


def test_same_id_in_independent_home_is_not_deleted_by_scoped_cleanup(pair, tmp_path, capsys):
    first, _, path = pair
    independent = tmp_path / ".multicodex/other"
    (independent / "sessions").mkdir(parents=True)
    other = independent / "sessions" / path.name
    other.write_bytes(path.read_bytes() + b'{"type":"event_msg"}\n')
    with closing(sqlite3.connect(independent / "state_5.sqlite")) as db, db:
        db.execute("CREATE TABLE threads(id TEXT PRIMARY KEY, rollout_path, updated_at, "
                   "source, thread_source, archived, model_provider, name)")
        db.execute("INSERT INTO threads VALUES(?,?,?,?,?,?,?,?)",
                   (EMPTY, str(other), 1, "cli", "user", 0, "openai", None))
    assert sessions.main(["--codex-home", str(first), "prune-empty", "-e", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["deleted"] == 1
    assert other.exists() and not path.exists()
    with closing(sqlite3.connect(independent / "state_5.sqlite")) as db:
        assert db.execute("SELECT id FROM threads").fetchone() == (EMPTY,)
