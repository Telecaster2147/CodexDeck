import os
from pathlib import Path
from threading import Event

import pytest

from codexdeck_management.session.disk_walk import walk


def test_shared_root_uses_only_matching_primary_directory(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    main = tmp_path / ".codex"
    child = tmp_path / "child"
    child.mkdir()
    sessions = main / "sessions"
    sessions.mkdir(parents=True)
    (sessions / "one").touch()
    (main / "unrelated").touch()
    (child / "sessions").symlink_to(os.path.relpath(sessions, child))
    (child / "archived_sessions").symlink_to(sessions)
    (sessions / "outside").symlink_to(tmp_path)
    (child / "plugins").symlink_to(main)
    seen = []
    assert walk([child], lambda path, _: seen.append(path), None) == 3
    assert seen == [Path("sessions/one")]
    seen.clear()
    assert walk([child, main], lambda path, _: seen.append(path), None) == 3
    assert set(seen) == {Path("sessions/one"), Path("unrelated")}
    sessions.rename(main / "old")
    sessions.symlink_to(main / "old")
    assert walk([child], lambda *_: pytest.fail(), None) == 3


def test_directory_replacement_permission_error_and_ancestor_links(tmp_path, monkeypatch):
    home = tmp_path / "home"
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path)
    for name in ("replace", "denied"):
        (home / name).mkdir(parents=True)
        (home / name / "one").touch()
    original = os.open

    def replace(name, flags, **kwargs):
        if name == "denied":
            raise PermissionError("private")
        if name == "replace":
            (home / name).rename(tmp_path / "old")
            (home / name).mkdir()
            (home / name / "injected").write_bytes(b"data")
        return original(name, flags, **kwargs)

    monkeypatch.setattr(os, "open", replace)
    assert walk([home, alias / "home", Path("/")], lambda *_: pytest.fail(), None) == 4


def test_cancel_during_walk(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "file").touch()
    stop = Event()
    with pytest.raises(InterruptedError):
        walk([tmp_path], lambda *_: stop.set(), stop)
    with pytest.raises(InterruptedError):
        walk([], lambda *_: pytest.fail(), stop)
