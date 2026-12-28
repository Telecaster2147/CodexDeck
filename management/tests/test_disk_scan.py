import os
from pathlib import Path

import pytest

from codexdeck_management.session.disk_scan import scan


def test_allocated_bytes_include_sidecars_and_deduplicate_across_homes(tmp_path, monkeypatch):
    home, peer = tmp_path / "first", tmp_path / "second"
    peer.mkdir()
    groups = {
        "state": ["session_index.jsonl", "state_5.sqlite", "state_5.sqlite-wal", "goals_1.sqlite"],
        "logs": ["logs_2.sqlite", "logs_2.sqlite-shm", "log/example.log"],
        "history": [
            "thread_history_1.sqlite",
            "thread_history_1.sqlite-wal",
            "thread_history_1.sqlite-shm",
        ],
        "plugin_tree": [".tmp/plugins/.git/index"],
        "plugins": ["plugins/cache/example/icon.png"],
        "installs": ["packages/app-server-daemon/releases/1.0.0/bin/example"],
        "images": ["generated_images/image.png"],
        "sessions": ["sessions/one.jsonl"],
        "archives": ["archived_sessions/one.jsonl"],
        "other": ["auth.json", "backup/state_5.sqlite", "logs_2.sqlite.old"],
    }
    expected = dict.fromkeys(groups, 0)
    for key, files in groups.items():
        for filename in files:
            path = home / filename
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"private")
            expected[key] += path.stat().st_blocks * 512
    (peer / "alias").hardlink_to(home / "sessions/one.jsonl")
    os.mkfifo(peer / "fifo")
    sparse = peer / "state_5.sqlite"
    with sparse.open("wb") as stream:
        stream.truncate(1 << 26)
    expected["state"] += sparse.stat().st_blocks * 512
    original = os.open

    def directories_only(name, flags, **kwargs):
        assert flags & os.O_DIRECTORY
        return original(name, flags, **kwargs)

    monkeypatch.setattr(os, "open", directories_only)
    monkeypatch.setattr(Path, "open", lambda *args, **kwargs: pytest.fail())
    assert scan([home, peer, home]) == {
        "bytes": sum(expected.values()),
        "categories": expected,
        "warnings": 0,
    }


def test_missing_root_only_adds_a_warning(tmp_path):
    empty = scan([])
    assert empty["bytes"] == empty["warnings"] == 0
    assert scan([tmp_path / "private"]) == {**empty, "warnings": 1}
