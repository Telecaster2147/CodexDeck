import json
from pathlib import Path

import pytest
from test_sessions import OLD, library, sessions  # noqa: F401

from codexdeck_management import sessions as backend
from codexdeck_management.session import catalog as sessions_catalog
from codexdeck_management.session import prune as sessions_prune

pytestmark = pytest.mark.usefixtures("sessions")


def test_prune_reuses_inventory_and_rechecks_new_dependencies(tmp_path, monkeypatch):
    root, peer = library(tmp_path, 2)
    for folder in backend.SHARED_SESSION_DIRS:
        (peer / folder).symlink_to(root / folder)
    load = backend.load_sessions
    loaded: list[Path] = []

    def count(home, **kwargs):
        loaded.append(home)
        return load(home, **kwargs)

    monkeypatch.setattr(sessions_catalog, "load_sessions", count)
    monkeypatch.setattr(sessions_prune, "load_sessions", count)
    args = backend.parse_command(["prune-archived", "--json"])
    _, _, targets = backend.plan_prune(args, "prune-archived", ("archived",))
    assert [row.id for row in targets] == [OLD]
    assert loaded == [root, peer]
    path = root / "sessions" / "rollout-dependent.jsonl"
    path.write_text(json.dumps({"type": "session_meta", "payload": {
        "id": "dependent", "forked_from_id": OLD,
    }}))
    with pytest.raises(RuntimeError, match="已变化"):
        backend.recheck_deletion(args, targets)
