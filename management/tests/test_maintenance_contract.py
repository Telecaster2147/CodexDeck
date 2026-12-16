from pathlib import Path

import pytest
from test_maintenance import sandbox as sandbox

from codexdeck_management import maintenance_backend as backend
from codexdeck_management import sessions


@pytest.mark.parametrize("op", ["prune-subagents", "repair-spawn-index"])
def test_scope_never_defaults_to_all(op):
    for step in ({"op": op}, {"op": op, "thread": "--all"}, {"op": op, "all": "yes"},
                 {"op": op, "all": True, "thread": "abc"}):
        with pytest.raises(ValueError):
            backend.command(step)
    assert "--all" in backend.command({"op": op, "all": True})


def test_overlap_blocked_before_first_delete(sandbox):
    from test_sessions import CHILD, MAIN

    first, second = sandbox
    assert sessions.main(["sync", "-e"]) == 0
    steps = [{"op": "delete", "home": str(h), "targets": [tid], "allow_main": True}
             for h, tid in [(first, MAIN), (second, CHILD)]]
    plans = backend.preview(steps)
    assert any("共享" in msg for p in plans for msg in p["issues"])
    with pytest.raises(RuntimeError, match="共享"):
        backend.execute(plans)
    assert all(tid in sessions.session_files(first) for tid in (MAIN, CHILD))


def test_primary_cannot_sync_to_itself(sandbox):
    with pytest.raises(ValueError, match="主 Home"):
        backend.command({"op": "sync", "home": str(sandbox[0])})


def test_maintenance_does_not_hide_partial_termination(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(backend.clean, "inspect_cleanup", lambda homes: SimpleNamespace(signature="ok"))
    monkeypatch.setattr(backend.clean, "cleanup_homes", lambda home: (Path.home(),))

    def partial(plan, report):
        report("TERM 10")
        raise RuntimeError("PID 11 protected")

    monkeypatch.setattr(backend.clean, "execute_cleanup", partial)
    messages, code, error = backend._apply({"step": {"op": "clean"}, "token": "ok"}, print)
    assert code == 2 and messages == ["TERM 10"] and "PID 11" in error


def test_read_only_plan_releases_lock_before_slow_work(sandbox, monkeypatch):
    original = backend.preview_step

    def checked(*args, **kwargs):
        with sessions.session_changes():
            pass
        return original(*args, **kwargs)

    with sessions.session_changes():
        pass
    monkeypatch.setattr(backend, "preview_step", checked)
    plan = backend.preview([{"op": "vacuum"}])
    assert not plan[0]["issues"]


def test_history_tools_accept_only_explicit_restores(sandbox):
    assert backend.command({"op": "history-stats"}) == ["history-stats", "--json"]
    assert backend.command({"op": "prune-history"}) == ["prune-history", "--json"]
    with pytest.raises(ValueError):
        backend.command({"op": "restore-history", "thread": "abc"})
    with pytest.raises(ValueError):
        backend.command({"op": "restore-history", "home": str(sandbox[0])})
    assert backend.command({"op": "recover"}) == ["recover-deletions", "--all", "--json"]
    summary = backend.preview([{"op": "history-stats"}])
    assert not summary[0]["issues"]
    with pytest.raises(RuntimeError):
        backend.execute(summary)


def test_global_recovery_scans_detached_home_and_rechecks_scope(sandbox, monkeypatch):
    first, second = sandbox
    journal = second / sessions.sessions_delete_journal.JOURNAL
    journal.write_text('{"version":1,"homes":{}}')
    assert not backend.preview([{"op": "recover", "home": str(first)}])[0]["details"]["targets"]
    plan = backend.preview([{"op": "recover"}])
    assert plan[0]["details"]["targets"][0]["journal_home"] == str(second)
    with monkeypatch.context() as patch:
        patch.setattr(backend, "scope_for", lambda *_: [first])
        assert backend._versions_changed(plan[0])
    assert backend.execute(plan)[0]["state"] == "已完成"
    assert not journal.exists()
    assert list(second.glob(".codex-sessions-delete-retained-*.json"))


def test_align_cannot_authorize_vacuum_of_replacement_database(sandbox, monkeypatch):
    db = sandbox[0] / "state_5.sqlite"
    plan = backend.preview([{"op": "align"}, {"op": "vacuum"}])
    original = backend._apply

    def replace_after_align(approved, report):
        result = original(approved, report)
        if approved["step"]["op"] == "align":
            saved = db.with_suffix(".previous")
            db.rename(saved)
            db.write_bytes(saved.read_bytes())
        return result

    monkeypatch.setattr(backend, "_apply", replace_after_align)
    status = backend.execute(plan)
    assert status[0]["state"] == "已完成"
    assert status[1]["state"] == "已阻塞"
    assert db.read_bytes() == db.with_suffix(".previous").read_bytes()


def test_migration_backup_can_recover_original_even_after_shared_file_changes(sandbox):
    first, second = sandbox
    folder = second / "sessions"
    folder.mkdir(exist_ok=True)
    original = next((first / "sessions").glob("*.jsonl"))
    content = original.read_bytes()
    (folder / original.name).write_bytes(content)
    result = backend.execute(backend.preview([{"op": "sync"}]))[0]
    assert result["state"] == "已完成"
    saved = next(Path(path) for path in result["result"]["retained"] if Path(path).name == "sessions")
    assert folder.is_symlink() and not saved.is_symlink()
    original.write_bytes(b"later revision")
    assert (saved / original.name).read_bytes() == content
