import json
import os
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from uuid import UUID

import pytest

from codexdeck_management import sessions as backend
from codexdeck_management.session import catalog as sessions_catalog
from codexdeck_management.session import guards as sessions_guards
from codexdeck_management.session import scope as sessions_scope

scan_codex_homes = backend.scan_codex_homes
MAIN, CHILD, OLD = (str(UUID(int=i)) for i in (1, 2, 3))


@pytest.fixture
def sessions(tmp_path, monkeypatch):
    monkeypatch.setattr(sessions_scope, "scan_codex_homes", lambda homes: {home: [] for home in homes})
    monkeypatch.setattr(sessions_guards, "quota_lock_path", lambda: tmp_path / "auto/home-wake.lock")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / ".codex"))
    monkeypatch.setenv("CODEX_APP_SERVER_EXECUTABLE", "/bin/false")
    monkeypatch.delenv("CODEX_SQLITE_HOME", raising=False)
    return vars(backend)


def library(base, count=5, size=3):
    homes = [base / ".codex", *(base / ".multicodex" / f"h{i}" for i in range(1, count))]
    root = homes[0]
    for sub in ("sessions", "archived_sessions"):
        (root / sub).mkdir(parents=True)
    rows = []
    for i in range(1, size + 1):
        tid = str(UUID(int=i))
        path = root / ("archived_sessions" if tid == OLD else "sessions") / f"rollout-{tid}.jsonl"
        path.write_text(json.dumps({"type": "session_meta", "payload": {"id": tid, "source": "cli"}}) + "\n")
        rows.append((tid, str(path), i, "cli", "subagent" if tid == CHILD else "user",
                     int(tid == OLD), "openai", None))
    (root / "session_index.jsonl").write_text(json.dumps(
        {"id": MAIN, "thread_name": "demo", "updated_at": "2026-01-01T01:00:00Z"}) + "\n")
    for home in homes:
        home.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(home / "state_5.sqlite")) as db, db:
            db.execute("CREATE TABLE threads(id TEXT PRIMARY KEY, rollout_path, updated_at, "
                       "source, thread_source, archived, model_provider, name)")
            db.executemany("INSERT INTO threads VALUES(?,?,?,?,?,?,?,?)", rows if home == root else rows[1:])
            db.execute("CREATE TABLE thread_spawn_edges(parent_thread_id, child_thread_id)")
            db.execute("INSERT INTO thread_spawn_edges VALUES(?,?)", (MAIN, CHILD))
        with closing(sqlite3.connect(home / "goals_1.sqlite")) as db, db:
            db.execute("CREATE TABLE thread_goals(thread_id TEXT PRIMARY KEY, goal_id, objective, "
                       "status, token_budget, tokens_used, time_used_seconds, created_at_ms, updated_at_ms)")
            db.execute("CREATE TABLE thread_goal_continuation_deferrals(thread_id)")
            db.execute("INSERT INTO thread_goals VALUES(?, 'g', ?, 'paused', NULL, 0, 0, ?, 10)",
                       (MAIN, home.name, homes.index(home) + 1))
    return homes


@pytest.mark.parametrize("preview", [[], ["--dry-run"]])
def test_sync_previews_without_changing_homes(tmp_path, sessions, monkeypatch, capsys, preview):
    root, peer = library(tmp_path, count=2)
    state = tmp_path / "state"
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    index = peer / "state_5.sqlite"
    original = index.read_bytes()
    run = sessions["main"]

    assert run(["sync", *preview]) == 0
    assert "使用 -e 执行" in capsys.readouterr().out
    assert run(["sync", *preview, "--json"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["source"] == str(root)
    assert plan["links"]
    assert not (peer / "sessions").exists()
    assert index.read_bytes() == original
    assert not state.exists()

    with pytest.raises(SystemExit) as error:
        run(["sync", "--dry-run", "-e"])
    assert error.value.code == 2
    assert not (peer / "sessions").exists()

    assert run(["sync", "--execute"]) == 0
    assert (peer / "sessions").samefile(root / "sessions")


def test_sync_align_and_prune(tmp_path, sessions, monkeypatch, capsys):
    homes = library(tmp_path)
    main = sessions["main"]
    assert main(["sync", "-e"]) == 0
    capsys.readouterr()
    assert main(["sync", "-e"]) == 0
    for home in homes:
        assert (home / "sessions").samefile(homes[0] / "sessions")
        with closing(sqlite3.connect(home / "state_5.sqlite")) as db:
            assert db.execute("SELECT name FROM threads WHERE id=?", (MAIN,)).fetchone() == ("demo",)
        assert sessions["read_goals"](home)[MAIN][0][2] == homes[-1].name
    scans = []
    original = sessions["session_files"]

    def scan(home):
        scans.append(home)
        return original(home)

    monkeypatch.setattr(sessions_catalog, "session_files", scan)
    capsys.readouterr()
    assert main(["list", "--all-homes", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["unique_rollouts"] == 3 and len(result["homes"]) == len(homes)
    assert len(scans) == 1
    scans.clear()
    assert main(["align", "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)) == len(homes)
    assert len(scans) == 1
    with closing(sqlite3.connect(homes[1] / "state_5.sqlite")) as db, db:
        db.execute("UPDATE threads SET rollout_path='bad', name='old' WHERE id=?", (MAIN,))
    assert main(["align", "-e"]) == 0
    with closing(sqlite3.connect(homes[1] / "state_5.sqlite")) as db:
        name, path = db.execute("SELECT name, rollout_path FROM threads WHERE id=?", (MAIN,)).fetchone()
        assert name == "demo" and Path(path).is_file()
    assert main(["prune-subagents", "--all", "-e"]) == 0
    assert main(["prune", "-e"]) == 0
    for home in homes:
        assert set(original(home)) == {MAIN}
        with closing(sqlite3.connect(home / "state_5.sqlite")) as db:
            assert db.execute("SELECT id FROM threads").fetchall() == [(MAIN,)]
            assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)


def test_distinct_archives_and_home_paths(tmp_path, sessions):
    homes = library(tmp_path, count=3)
    for home in homes[1:]:
        (home / "sessions").symlink_to(homes[0] / "sessions")
    (homes[1] / "archived_sessions").symlink_to(homes[0] / "archived_sessions")
    catalogs = sessions["session_catalogs"](homes)
    assert all(catalogs[h] == sessions["session_files"](h) for h in homes)
    assert OLD not in catalogs[homes[-1]]


def test_ordered_bounded_parallelism_and_errors(sessions):
    barrier = threading.Barrier(3, timeout=4)

    def work(i):
        if i < 3:
            barrier.wait()
        return threading.get_ident()

    results = sessions["home_map"](range(9), work)
    assert list(results) == list(range(9)) and len(set(results.values())) == 3
    with pytest.raises(ZeroDivisionError):
        sessions["home_map"]([1, 0], lambda n: 1 / n)


def test_guard_hardlink_and_busy_home(tmp_path, sessions, monkeypatch):
    homes = library(tmp_path, 2)
    proc = tmp_path / "proc" / "91"
    proc.mkdir(parents=True)
    (proc / "status").write_text(f"Uid: {os.getuid()}\n")
    (proc / "comm").write_text("codex")
    (proc / "cmdline").write_bytes(b"codex\\0resume")
    (proc / "environ").write_bytes(f"CODEX_HOME={homes[1]}".encode())
    matches = scan_codex_homes(homes, proc.parent)
    assert not matches[homes[0]] and matches[homes[1]][0][0] == 91
    monkeypatch.setattr(sessions_scope, "scan_codex_homes", lambda _: matches)
    assert sessions["main"](["sync", "-e"]) == 2
    monkeypatch.setattr(sessions_scope, "scan_codex_homes", lambda _: {})
    (tmp_path / "alias").hardlink_to(homes[1] / "state_5.sqlite")
    assert sessions["main"](["sync", "-e"]) == 2
    assert not (homes[1] / "sessions").exists()


def test_clear_after_cached_sync_and_conflict(tmp_path, sessions):
    homes = library(tmp_path, 3)
    main = sessions["main"]
    assert main(["sync", "-e"]) == 0
    marker = homes[1] / "sessions" / ".codex-auto-goal-clears" / MAIN
    marker.parent.mkdir()
    marker.write_text("1000\n")
    assert main(["align", "-e"]) == 0
    assert all(not sessions["read_goals"](home) for home in homes)
    assert main(["sync", "-e"]) == 0
    assert all(not sessions["read_goals"](home) for home in homes)


def test_merge_conflict_aborts_before_install(tmp_path, sessions):
    homes = library(tmp_path, 3)
    (homes[1] / "sessions" / "folder").mkdir(parents=True)
    (homes[1] / "sessions" / "folder" / "file").touch()
    (homes[2] / "sessions").mkdir()
    (homes[2] / "sessions" / "folder").touch()
    assert sessions["main"](["sync", "-e"]) == 2
    assert not (homes[0] / "sessions" / "folder").exists()
    assert all(not (home / "sessions").is_symlink() for home in homes)


def test_fork_dependency_blocks_shared_prune(tmp_path, sessions):
    homes = library(tmp_path, 3)
    main = sessions["main"]
    assert main(["sync", "-e"]) == 0
    path = homes[1] / "sessions" / f"rollout-{MAIN}.jsonl"
    row = json.loads(path.read_text())
    row["payload"]["forked_from_id"] = OLD
    path.write_text(json.dumps(row) + "\n")
    assert main(["prune", "-e"]) == 0
    for home in homes:
        assert set(sessions["session_files"](home)) == {MAIN, CHILD, OLD}


def test_resume_repairs_one_tree_with_busy_peers_and_keeps_bulk_guard(tmp_path, sessions, monkeypatch):
    first, target = library(tmp_path, 2)
    (target / "sessions").symlink_to(first / "sessions")
    child = next((first / "sessions").glob(f"*{CHILD}*"))
    child.write_text(json.dumps({"type": "session_meta", "payload": {
        "id": CHILD, "source": {"subagent": {"thread_spawn": {"parent_thread_id": MAIN}}}
    }}))
    for home in (first, target):
        with closing(sqlite3.connect(home / "state_5.sqlite")) as db, db:
            db.execute("ALTER TABLE thread_spawn_edges ADD COLUMN status TEXT DEFAULT 'closed'")
            db.execute("CREATE UNIQUE INDEX child ON thread_spawn_edges(child_thread_id)")
            if home == target:
                db.execute("DELETE FROM thread_spawn_edges")
    monkeypatch.setattr(sessions_scope, "scan_codex_homes",
                        lambda homes: {h: [(123, "app-server")] for h in homes})
    run = sessions["main"]
    args = ["--codex-home", str(target), "repair-spawn-index"]
    assert run([*args, "--all", "-e"]) == 2
    assert run([*args, "-e"]) == 2
    with backend.lock_thread_writer(target, CHILD):
        assert run([*args, MAIN, "-e"]) == 2
    with backend.lock_thread_writer(target, OLD):
        assert run([*args, MAIN, "-e"]) == 0
    with closing(sqlite3.connect(target / "state_5.sqlite")) as db:
        assert db.execute("SELECT parent_thread_id, child_thread_id FROM thread_spawn_edges").fetchall() == [
            (MAIN, CHILD)
        ]


def test_resume_waits_for_busy_mutation_lock_without_skipping_home(tmp_path, sessions):
    homes = library(tmp_path, 1)
    lock = backend.session_changes()
    lock.__enter__()
    release = threading.Timer(.3, lambda: lock.__exit__(None, None, None))
    release.start()
    try:
        with pytest.raises(RuntimeError, match="写入操作"):
            with backend.session_changes():
                pass
        # The same destination should succeed after maintenance releases its lock.
        assert sessions["main"](["--codex-home", str(homes[0]), "repair-spawn-index", MAIN, "-e"]) == 0
    finally:
        release.join()


@pytest.mark.parametrize("argv", [["instances"], ["instances", "prune", "-e"],
                                  ["--cockpit-dir", "external", "list"]])
def test_removed_external_commands_are_rejected_before_dispatch(argv):
    with pytest.raises(SystemExit) as error:
        backend.build_parser().parse_args(argv)
    assert error.value.code == 2


def test_conflicting_first_titles_survive_sync_and_align(tmp_path, sessions, capsys):
    root, peer = library(tmp_path, 2)
    run = sessions["main"]
    name = "Automatically generated"
    row = {"id": MAIN, "thread_name": name, "updated_at": "2026-02-01T00:00:00Z"}
    index = peer / "session_index.jsonl"
    index.write_text(json.dumps(row) + "\n")
    assert run(["sync", "-e", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["unresolved_names"] == 1
    assert run(["align", "-e", "--json"]) == 0
    assert all(item["thread_name_conflicts"] == 1 for item in json.loads(capsys.readouterr().out))
    assert sessions["read_thread_names"](root)[MAIN]["thread_name"] == "demo"
    assert sessions["read_thread_names"](peer)[MAIN]["thread_name"] == name
    with index.open("a") as f:
        f.write(json.dumps(dict(row, thread_name="demo", updated_at="2026-03-01T00:00:00Z")) + "\n")
    assert run(["align", "-e"]) == 0
    for home in root, peer:
        with closing(sqlite3.connect(home / "state_5.sqlite")) as db:
            assert db.execute("SELECT name FROM threads WHERE id=?", (MAIN,)).fetchone() == ("demo",)
