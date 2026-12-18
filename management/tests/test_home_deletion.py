from unittest.mock import Mock

import pytest

from codex_auto import homes


def test_home_with_unprotected_assets_cannot_be_deleted(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setattr(homes, "codex_home_in_use", lambda home: None)
    child = homes.create_home("work")
    for relative, value in {
        "generated_images/one.png": b"child image",
        "skills/custom/SKILL.md": b"custom skill",
        ".migration-backup": b"backup",
    }.items():
        path = child / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value)
    main = homes.home_path(homes.DEFAULT_HOME)
    (main / "generated_images").mkdir()
    external = main / "generated_images/one.png"
    external.write_bytes(b"different primary image")
    (child / "external").symlink_to(external.parent, target_is_directory=True)
    preserve = Mock()
    monkeypatch.setattr(homes.subprocess, "run", preserve)
    with pytest.raises(ValueError, match="generated_images"):
        homes.delete_home("work")
    assert (child / "generated_images/one.png").read_bytes() == b"child image"
    assert (child / "skills/custom/SKILL.md").read_bytes() == b"custom skill"
    assert (child / ".migration-backup").read_bytes() == b"backup"
    assert (child / "external").is_symlink()
    assert external.read_bytes() == b"different primary image"
    preserve.assert_not_called()


def test_retire_preserves_populated_home_and_refuses_archive_conflict(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setattr(homes, "codex_home_in_use", lambda home: None)
    child = homes.create_home("work")
    files = {
        "generated_images/one.png": b"original image",
        "skills/.system/tool/SKILL.md": b"system skill",
        "skills/work/SKILL.md": b"custom skill",
        "packages/example/install.lock": b"",
        "auth.json": b"test login",
        "thread_history_1.sqlite": b"independent history",
        ".migration-backup": b"migration",
    }
    for relative, data in files.items():
        path = child / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    main = homes.home_path(homes.DEFAULT_HOME)
    external = main / "sessions" / "rollout.jsonl"
    external.write_bytes(b"shared")
    (child / "rollout-ref").symlink_to(external)

    plan = homes.describe_home_inventory("work")
    preview = plan.describe(retire=True)
    assert "generated_images" in preview and "14 B" in preview
    assert "skills" in preview and ".migration-backup" in preview
    (child / "stale-review").touch()
    with pytest.raises(ValueError, match="重新预览"):
        homes.delete_home("work", expected=plan, retire=True)
    (child / "stale-review").unlink()
    archived = homes.delete_home("work", expected=homes.describe_home_inventory("work"), retire=True)
    assert archived == child.parent / ".retired/work/home"
    assert not child.exists()
    assert homes.list_homes() == [homes.DEFAULT_HOME]
    assert archived.parent.stat().st_mode & 0o777 == 0o700
    for relative, data in files.items():
        assert (archived / relative).read_bytes() == data
    assert (archived / "rollout-ref").resolve() == external
    assert (archived / "sessions/rollout.jsonl").read_bytes() == b"shared"

    replacement = homes.create_home("work")
    (replacement / "another-backup").touch()
    with pytest.raises(ValueError, match="已有"):
        homes.delete_home("work", expected=homes.describe_home_inventory("work"), retire=True)
    assert (replacement / "another-backup").exists()
    assert (archived / "auth.json").read_bytes() == b"test login"


@pytest.mark.parametrize("mode", ["purge", "archive", "changed", "independent", "backup", "busy", "history", "peer"])
def test_explicit_removal_modes(tmp_path, monkeypatch, mode):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setattr(homes, "codex_home_in_use", lambda home: 123 if mode == "busy" else None)
    child = homes.create_home("work")
    shared = child / "sessions" / "rollout.jsonl"
    shared.write_text("shared")
    if mode == "archive":
        result = homes.delete_home("work", expected=homes.describe_home_inventory("work"), retire=True)
        assert (result / "sessions/rollout.jsonl").read_text() == "shared"
        return
    local = child / "cache/deep"
    local.mkdir(parents=True)
    (local / "link").symlink_to(shared.parent.resolve(), target_is_directory=True)
    (local / "image").write_text("image")
    (local / "copy").hardlink_to(local / "image")
    if mode == "independent":
        (child / "archived_sessions").unlink()
        (child / "archived_sessions").mkdir()
        (child / "archived_sessions/only.jsonl").write_text("only")
    if mode == "peer":
        peer = homes.create_home("other")
        (peer / "sessions").unlink()
        (peer / "sessions").symlink_to(local)
    if mode == "backup":
        (child / ".session-sync-backup-test").mkdir()
    if mode == "history":
        (child / "thread_history_1.sqlite").write_text("broken")
        monkeypatch.setattr(homes.subprocess, "run", Mock(return_value=Mock(returncode=2, stderr="conflict")))
    plan = homes.describe_home_inventory("work")
    if mode == "changed":
        (local / "image").write_text("other")
    if mode == "purge":
        homes.delete_home("work", expected=plan, purge=True)
        assert not child.exists()
        assert not (child.parent / ".retired").exists()
    else:
        with pytest.raises(ValueError):
            homes.delete_home("work", expected=plan, purge=True)
        assert (local / "image").exists()
    assert (tmp_path / ".codex/sessions/rollout.jsonl").read_text() == "shared"


def test_purge_preserves_newer_history_before_removing_local_images(tmp_path, monkeypatch):
    import sqlite3
    from contextlib import closing

    from test_history_space import TID, image_fixture
    from test_history_space import homes as fixture

    from codexdeck_management import sessions
    from codexdeck_management.session import history as sessions_history

    library = fixture.__wrapped__(tmp_path, monkeypatch)
    primary, _, child = library
    body = image_fixture(library)
    original = body.read_bytes()
    (child / "generated_images").mkdir()
    (child / "generated_images" / "local.png").write_bytes(b"image")
    monkeypatch.setattr(homes, "codex_home_in_use", lambda home: None)
    monkeypatch.setattr(sessions_history, "resolve_codex_bin", lambda *_: None)

    def preserve(command, **kw):
        return Mock(returncode=sessions.main(command[3:]), stderr="")

    monkeypatch.setattr(homes.subprocess, "run", preserve)
    homes.delete_home(child.name, expected=homes.describe_home_inventory(child.name), purge=True)
    assert not child.exists() and body.read_bytes() == original
    with closing(sqlite3.connect(primary / "thread_history_1.sqlite")) as db:
        assert db.execute("SELECT next_rollout_byte_offset FROM thread_history_projection_state "
                          "WHERE thread_id=?", (TID,)).fetchone() == (len(original),)
