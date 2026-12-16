import json

from test_maintenance import sandbox as sandbox
from test_session_deletion_guards import update
from test_sessions import MAIN

from codexdeck_management import maintenance_backend as backend
from codexdeck_management import sessions


def test_sync_can_expose_second_path_for_same_approved_header(sandbox):
    main, peer = sandbox
    for folder in sessions.SHARED_SESSION_DIRS:
        (peer / folder).symlink_to(main / folder)
    path = peer / "sessions" / f"rollout-{MAIN}.jsonl"
    header = json.loads(path.read_text())
    header["payload"]["creator_account_id"] = "fixture"
    path.write_text(json.dumps(header) + "\n")
    update(peer, "INSERT INTO threads VALUES(?,?,?,?,?,?,?,?)",
           (MAIN, str(path), 1, "cli", "user", 0, "openai", None))
    update(main, "DELETE FROM threads WHERE id=?", (MAIN,))
    plan = backend.preview([{"op": "sync"}, {"op": "align"}, {"op": "vacuum"}])
    assert all(not p["issues"] for p in plan)
    rows = backend.execute(plan)
    assert [row["state"] for row in rows] == ["已完成"] * 3, [r.get("error") for r in rows]
    assert "creator_account_id" not in json.loads(path.read_text())["payload"]


def test_changed_shared_file_still_blocks_and_persists_safe_reason(sandbox, monkeypatch):
    main, peer = sandbox
    for folder in sessions.SHARED_SESSION_DIRS:
        (peer / folder).symlink_to(main / folder)
    path = main / "sessions" / f"rollout-{MAIN}.jsonl"
    header = json.loads(path.read_text())
    header["payload"]["creator_account_id"] = "fixture"
    path.write_text(json.dumps(header) + "\n")
    plan = backend.preview([{"op": "sync"}, {"op": "align"}])
    original = backend._apply

    def change(approved, report):
        result = original(approved, report)
        if approved["step"]["op"] == "sync":
            with path.open("a") as stream:
                stream.write("private-sample\n")
        return result

    monkeypatch.setattr(backend, "_apply", change)
    assert backend.execute(plan)[1]["state"] == "已阻塞"
    saved = backend.last_run()
    assert "未预期的文件变化" in saved["steps"][1]["error"]
    assert str(main) not in str(saved) and MAIN not in str(saved)
    assert "creator_account_id" in path.read_text()


def test_diagnostic_does_not_copy_arbitrary_errors(sandbox):
    backend._save_status([{"op": "align", "state": "已阻塞", "error": "private-sample"}])
    assert "private-sample" not in str(backend.last_run())
