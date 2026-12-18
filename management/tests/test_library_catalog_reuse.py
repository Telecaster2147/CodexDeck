import os
from collections import Counter
from pathlib import Path

from test_sessions import MAIN, library

from codexdeck_management import library_data


def test_library_reads_shared_headers_once_with_partial_roots_and_hardlinks(tmp_path, monkeypatch):
    root, peer, independent = library(tmp_path, 3)
    (peer / "sessions").symlink_to(root / "sessions")
    for folder in ("sessions", "archived_sessions"):
        (independent / folder).mkdir()
    source = next((root / "sessions").glob(f"*{MAIN}*"))
    os.link(source, independent / "sessions" / source.name)
    monkeypatch.setattr(library_data, "homes", lambda: [root, peer, independent])
    calls = Counter()
    open_path = Path.open

    def count_headers(path, *args, **kwargs):
        if path.name.startswith("rollout-"):
            calls[path.stat().st_ino] += 1
        return open_path(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", count_headers)
    data = library_data.read_library()
    assert data.total_files == 3
    assert list(calls.values()) == [1, 1, 1]
    (entry,) = [entry for entry in data.entries if entry.thread == MAIN]
    assert set(entry.file_homes) == {root, peer, independent}
    assert entry.missing == {peer, independent}
    assert entry.file_homes[peer] == peer / "sessions" / source.name
    assert not entry.empty and not entry.conflict
