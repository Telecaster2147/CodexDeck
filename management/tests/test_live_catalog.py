import pytest
from test_sessions import MAIN, library

from codexdeck_management.session.live_catalog import inventory, shared_homes
from codexdeck_management.session.live_evidence import _header


def test_scope_excludes_independent_archives_and_duplicate_ids(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CODEX_SQLITE_HOME", raising=False)
    root, peer, independent = library(tmp_path, 3)
    for home in (peer, independent):
        (home / "sessions").symlink_to(root / "sessions")
    (peer / "archived_sessions").symlink_to(root / "archived_sessions")
    (independent / "archived_sessions").mkdir()
    assert shared_homes(peer) == [root, peer]
    assert not shared_homes(independent)
    files, _, _ = inventory(peer, {MAIN})
    assert list(files) == [MAIN]
    original = files[MAIN][0][0]
    duplicate = root / "archived_sessions" / original.name
    duplicate.write_bytes(original.read_bytes())
    assert len(inventory(peer)[0][MAIN]) == 2
    duplicate.unlink()
    duplicate.symlink_to(original)
    with pytest.raises(ValueError, match="unsafe rollout"):
        inventory(peer)


def test_header_identity_and_library_boundary(tmp_path):
    [root] = library(tmp_path, 1)
    files, _, _ = inventory(root)
    path = files[MAIN][0][0]
    roots = (root / "sessions", root / "archived_sessions")
    with pytest.raises(ValueError, match="metadata"):
        _header(path, roots, False, "wrong")
    with pytest.raises(ValueError, match="outside"):
        _header(path, roots, True, MAIN)
