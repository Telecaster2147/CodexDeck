import json
import sqlite3
from contextlib import closing

import pytest
from test_sessions import CHILD, MAIN, OLD, library
from test_sessions import sessions as sessions

from codexdeck_management import sessions as backend
from codexdeck_management.session import prune as sessions_prune
from codexdeck_management.session import scope as sessions_scope

pytestmark = pytest.mark.usefixtures("sessions")


def row(home, tid):
    with closing(sqlite3.connect(home / "state_5.sqlite")) as db:
        return db.execute("SELECT rollout_path FROM threads WHERE id = ?", (tid,)).fetchone()


def update(home, statement, values=()):
    with closing(sqlite3.connect(home / "state_5.sqlite")) as db, db:
        db.execute(statement, values)


def shared_homes(tmp_path):
    first, second = library(tmp_path, 2)
    for name in backend.SHARED_SESSION_DIRS:
        (second / name).symlink_to(first / name)
    return first, second


def test_current_external_shared_home_is_checked_but_independent_copy_is_ignored(
    tmp_path, monkeypatch, capsys,
):
    [first] = library(tmp_path, 1)
    external = tmp_path / "external"
    external.mkdir()
    for name in backend.SHARED_SESSION_DIRS:
        (external / name).symlink_to(first / name)
    monkeypatch.setenv("CODEX_HOME", str(external))
    monkeypatch.setattr(sessions_scope, "scan_codex_homes",
                        lambda homes: {h: [(91, "mock client")] if h == external else [] for h in homes})
    args = ["--codex-home", str(first), "delete", OLD, "--json"]
    assert backend.main(args) == 0
    assert str(external) in json.loads(capsys.readouterr().out)["affected_homes"]
    assert backend.main(args + ["-e"]) == 2
    assert row(first, OLD) and (first / "archived_sessions" / f"rollout-{OLD}.jsonl").is_file()

    independent = tmp_path / "separate"
    independent.mkdir()
    [other] = library(independent, 1)
    monkeypatch.setenv("CODEX_HOME", str(other))
    assert backend.main(args) == 0
    assert json.loads(capsys.readouterr().out)["affected_homes"] == [str(first)]
    assert row(other, OLD)


@pytest.mark.parametrize("command", [("delete", OLD), ("prune-archived",)])
def test_raw_peer_pointer_blocks_deletion(tmp_path, capsys, command):
    first, peer = shared_homes(tmp_path)
    path = tmp_path / "unrelated.jsonl"
    path.write_text("independent")
    update(peer, "UPDATE threads SET rollout_path=? WHERE id=?", (str(path), OLD))
    args = ["--codex-home", str(first), *command, "--json"]
    assert backend.main(args) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["target_count"] == 0 and OLD in preview["skipped_shared"]
    assert backend.main(args + ["-e"]) == 0
    assert row(peer, OLD) == (str(path),) and row(first, OLD)
    assert path.read_text() == "independent"


@pytest.mark.parametrize("evidence", ["attached", "rollout", "peer_edge"])
def test_unapproved_relation_blocks_parent_deletion(tmp_path, capsys, evidence):
    first, peer = shared_homes(tmp_path)
    for home in (first, peer):
        update(home, "DELETE FROM thread_spawn_edges")
    if evidence == "attached":
        update(peer, "ALTER TABLE threads ADD COLUMN attached_thread_parent_id")
        update(peer, "UPDATE threads SET attached_thread_parent_id=? WHERE id=?", (MAIN, CHILD))
    elif evidence == "rollout":
        path = first / "sessions" / "rollout-unindexed.jsonl"
        path.write_text(json.dumps({"type": "session_meta", "payload": {"id": "unindexed", "source": {
            "subagent": {"thread_spawn": {"parent_thread_id": MAIN}},
        }}}))
    else:
        update(peer, "INSERT INTO thread_spawn_edges VALUES (?, ?)", (MAIN, "unindexed"))
    assert backend.main(["delete", MAIN, "--allow-main", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["target_count"] == 0 and MAIN in result["skipped_shared"]


def test_missing_native_does_not_align_unrelated_rows(tmp_path, monkeypatch):
    [first] = library(tmp_path, 1)
    update(first, "UPDATE threads SET rollout_path='stale' WHERE id=?", (MAIN,))
    monkeypatch.setattr(sessions_prune, "resolve_codex_bin", lambda *_args: None)
    assert backend.main(["delete", OLD, "-e", "--json"]) == 2
    assert row(first, MAIN) == ("stale",) and row(first, OLD)


def test_batch_checks_every_library_before_deleting(tmp_path):
    first, second = library(tmp_path, 2)
    for label in backend.SHARED_SESSION_DIRS:
        (second / label).mkdir()
    path = second / "archived_sessions" / f"rollout-{OLD}.jsonl"
    path.write_bytes((first / "archived_sessions" / path.name).read_bytes())
    update(second, "UPDATE threads SET rollout_path=? WHERE id=?", (str(path), OLD))
    args = backend.parse_command(["prune-archived", "-e", "--json"])
    args.approved_targets = {str(first): [OLD], str(second): []}
    with pytest.raises(RuntimeError, match="重新预览"):
        backend.run_command(args)
    assert row(first, OLD) and row(second, OLD)
