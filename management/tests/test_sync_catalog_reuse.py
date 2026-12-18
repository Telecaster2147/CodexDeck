import json
import sqlite3
from collections import Counter
from contextlib import closing

import pytest
from test_sessions import library, sessions  # noqa: F401

from codexdeck_management import sessions as backend
from codexdeck_management.session import catalog as sessions_catalog

pytestmark = pytest.mark.usefixtures("sessions")


def test_sync_preview_scans_a_shared_active_root_once(tmp_path, monkeypatch, capsys):
    root, first, second = library(tmp_path, 3)
    for home in (first, second):
        (home / "sessions").symlink_to(root / "sessions")
    (first / "archived_sessions").symlink_to(root / "archived_sessions")
    with closing(sqlite3.connect(second / "state_5.sqlite")) as db, db:
        db.execute("DELETE FROM threads")
    read = sessions_catalog.read_rollout_header
    opened = Counter()

    def count(path):
        opened[path.resolve()] += 1
        return read(path)

    monkeypatch.setattr(sessions_catalog, "read_rollout_header", count)
    assert backend.main(["sync", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["missing_indexes"] == {
        str(root): 0,
        str(first): 1,
        str(second): 2,
    }
    assert len(opened) == 3 and set(opened.values()) == {1}
    assert not (second / "archived_sessions").exists()
