"""Cross-command state ownership and disposable cache locations."""

import json

from codexdeck_management import clean, maintenance_backend, sessions
from codexdeck_management.session import goals as sessions_goals


def test_registry_and_maintenance_follow_state_and_preview_is_read_only(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    root = tmp_path / "state/codex-sessions"
    with sessions.session_changes(preview=True):
        assert sessions.registered_homes() == set()
        assert maintenance_backend.last_run() is None
    assert not root.exists()
    extra = tmp_path / "extra"
    extra.mkdir()
    with sessions.session_changes():
        assert (root / "mutation.lock").is_file()
        sessions.atomic_json(sessions.linked_home_registry(), [str(extra)])
        maintenance_backend._save_status([{"op": "align", "state": "ok"}])
    assert (root / "linked-homes.json").is_file()
    assert (root / "last-maintenance.json").is_file()
    assert extra in clean.cleanup_homes(None)
    assert extra in sessions.managed_session_homes()
    assert not (tmp_path / ".local").exists()
    monkeypatch.setenv("XDG_STATE_HOME", "relative")
    assert sessions.linked_home_registry() == (
        tmp_path / ".local/state/codex-sessions/linked-homes.json"
    )
    assert extra not in clean.cleanup_homes(None)


def test_goal_offsets_are_rebuildable_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))

    def collect(*args, cache, **kwargs):
        previous, updated = cache
        updated["sample"] = previous.get("sample", 0) + 1
        return {}

    monkeypatch.setattr(sessions_goals, "collect_goals", collect)
    sessions.sync_goal_catalog([], {}, persist=False)
    assert not (tmp_path / "cache").exists()
    sessions.sync_goal_catalog([], {})
    sessions.sync_goal_catalog([], {})
    path = tmp_path / "cache/codex-sessions/goal-offsets-v1.json"
    assert json.loads(path.read_bytes()) == {"sample": 2}
    monkeypatch.setenv("XDG_CACHE_HOME", "relative")
    sessions.sync_goal_catalog([], {})
    path = tmp_path / ".cache/codex-sessions/goal-offsets-v1.json"
    assert json.loads(path.read_bytes()) == {"sample": 1}
