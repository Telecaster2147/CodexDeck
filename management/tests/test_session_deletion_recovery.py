import json

import pytest
from test_session_deletion_guards import row, shared_homes, update
from test_sessions import OLD, library
from test_sessions import sessions as sessions

from codexdeck_management import sessions as backend
from codexdeck_management import sessions_delete_journal as recovery

pytestmark = pytest.mark.usefixtures("sessions")


@pytest.mark.parametrize("stage", ["journal", "body", "peer", "replacement", "pointer", "database"])
def test_recovery_is_explicit_retryable_and_generation_safe(tmp_path, capsys, monkeypatch, stage):
    first, second = shared_homes(tmp_path)
    body = first / "archived_sessions" / f"rollout-{OLD}.jsonl"
    content = body.read_bytes()
    pending = first / recovery.JOURNAL
    real_prepare = recovery.prepare
    real_cleanup = backend.cleanup_sqlite_fallback

    def interrupt_prepare(*args):
        real_prepare(*args)
        raise KeyboardInterrupt

    def interrupt_finish(*args):
        if stage == "peer":
            real_cleanup(first, first / "state_5.sqlite", [OLD])
        raise KeyboardInterrupt

    with monkeypatch.context() as patches:
        patches.setattr(recovery, "prepare" if stage == "journal" else "finish_new",
                        interrupt_prepare if stage == "journal" else interrupt_finish)
        assert backend.main(["delete", OLD, "-e"]) == 130
    assert pending.is_file() and body.exists() == (stage == "journal")
    assert backend.main(["prune-ghosts", "-e"]) == 2
    assert pending.is_file() and row(second, OLD)

    if stage == "replacement":
        body.write_bytes(content)
    if stage == "pointer":
        unrelated = tmp_path / "new-index.jsonl"
        unrelated.write_text("unrelated")
        update(second, "UPDATE threads SET rollout_path=? WHERE id=?", (str(unrelated), OLD))
    if stage == "database":
        db = second / "state_5.sqlite"
        saved = db.with_suffix(".previous")
        db.rename(saved)
        db.write_bytes(saved.read_bytes())

    before = pending.read_bytes()
    capsys.readouterr()
    recover = ["recover-deletions", "--json"]
    should_clean = stage in {"body", "peer"}
    assert backend.main(recover) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["target_count"] == int(should_clean)
    assert preview["targets"][0]["ids"] == ([OLD] if should_clean else [])
    assert pending.read_bytes() == before and row(second, OLD)
    assert backend.main(recover + ["-e"]) == 0
    assert json.loads(capsys.readouterr().out)["deleted"] == int(should_clean)
    assert not pending.exists()
    assert bool(row(second, OLD)) == (not should_clean)
    assert bool(row(first, OLD)) == (not should_clean)
    assert body.exists() == (stage in {"journal", "replacement"})
    assert bool(list(first.glob(".codex-sessions-delete-retained-*.json"))) == (not should_clean)
    assert backend.main(recover + ["-e"]) == 0
    assert json.loads(capsys.readouterr().out)["targets"] == []


def test_legacy_journal_is_archived_with_all_metadata_preserved(tmp_path, capsys):
    first, second = shared_homes(tmp_path)
    (first / "archived_sessions" / f"rollout-{OLD}.jsonl").unlink()
    pending = first / recovery.JOURNAL
    old = json.dumps({"version": 1, "homes": {str(first): {"ids": [OLD]}}})
    pending.write_text(old)
    assert backend.main(["recover-deletions", "--json", "-e"]) == 0
    assert json.loads(capsys.readouterr().out)["deleted"] == 0
    assert row(first, OLD) and row(second, OLD)
    [archived] = first.glob(".codex-sessions-delete-retained-*.json")
    assert archived.read_text() == old and not pending.exists()


def test_confirmation_rejects_a_changed_recovery_plan(tmp_path, capsys, monkeypatch):
    first, second = shared_homes(tmp_path)
    with monkeypatch.context() as patches:
        def interrupt(*_):
            raise KeyboardInterrupt

        patches.setattr(recovery, "finish_new", interrupt)
        assert backend.main(["delete", OLD, "-e"]) == 130
    capsys.readouterr()
    assert backend.main(["recover-deletions", "--json"]) == 0
    approved = json.loads(capsys.readouterr().out)["targets"]
    update(second, "UPDATE threads SET updated_at=updated_at+1 WHERE id=?", (OLD,))
    args = backend.parse_command(["recover-deletions", "--json", "-e"])
    args.approved_recovery = approved
    with pytest.raises(RuntimeError, match="重新预览"):
        backend.run_command(args)
    assert row(first, OLD) and row(second, OLD) and (first / recovery.JOURNAL).is_file()


def test_all_homes_finds_journal_in_a_registered_independent_home(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg-state"))
    [first] = library(tmp_path, 1)
    external = tmp_path / "external"
    external.mkdir()
    [other] = library(external, 1)
    backend.private_directory(backend.linked_home_registry().parent)
    backend.atomic_json(backend.linked_home_registry(), [str(other)])
    (other / recovery.JOURNAL).write_text(json.dumps([OLD]))
    args = ["--codex-home", str(first), "recover-deletions", "--json"]
    assert backend.main(args) == 0
    assert not json.loads(capsys.readouterr().out)["targets"]
    assert backend.main(args + ["--all"]) == 0
    assert [target["journal_home"] for target in json.loads(capsys.readouterr().out)["targets"]] == [str(other)]
