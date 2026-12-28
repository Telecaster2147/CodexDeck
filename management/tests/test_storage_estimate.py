import threading

import pytest

from codex_auto import space
from codexdeck_management import storage_estimate, storage_report


def test_summary_reuses_dedup_without_execution(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    paths = []
    for home in (tmp_path / ".codex", tmp_path / ".multicodex" / "second"):
        path = home / space.REMOTE_CACHE / "tool/1.0.0/assets/icon.png"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"fixture")
        paths.append(path)
    expected = paths[0].stat().st_blocks * 512
    for stop in (None, threading.Event()):
        data = storage_report.analyze(stop=stop)
        assert data["homes"] == 2
        assert data["categories"]["plugins"] == 2 * expected
        assert data["dedup"] == expected and data["history"] == 0
        assert not paths[0].samefile(paths[1])
        assert str(tmp_path) not in str(data)


def test_failed_estimates_are_not_reported_as_zero(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    root = tmp_path / ".codex"
    (root / "packages").mkdir(parents=True)
    (root / "packages/asset").write_bytes(b"asset")
    (root / "thread_history_1.sqlite").write_bytes(b"invalid")
    monkeypatch.setattr(space, "inspect_installs", lambda: {"blockers": ["sensitive"]})
    data = storage_report.analyze()
    assert data["history"] is data["dedup"] is None
    assert "sensitive" not in str(data)
    stop = threading.Event()
    stop.set()
    with pytest.raises(InterruptedError):
        storage_estimate.estimates({}, {}, stop)
    with pytest.raises(InterruptedError):
        storage_report.analyze(stop=stop)
