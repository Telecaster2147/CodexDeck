import os
import sqlite3
from contextlib import closing

from test_history_space import homes as homes
from test_history_space import image_fixture

from codex_auto import history_plan
from codexdeck_management import storage_report


def test_history_estimate_respects_protected_prefix_and_idle_state(homes, monkeypatch):
    body = image_fixture(homes)
    monkeypatch.setattr(history_plan, "MIB", 0)
    assert storage_report.analyze()["history"] == 0
    os.utime(body, (1, 1))
    with closing(sqlite3.connect(homes[1] / "thread_history_1.sqlite")) as db:
        size = db.execute("SELECT length(item_json) FROM thread_items").fetchone()[0]
    assert storage_report.analyze()["history"] == size
    with closing(sqlite3.connect(homes[1] / "thread_history_1.sqlite")) as db:
        db.execute("UPDATE thread_items SET item_json='unique'")
        db.commit()
    assert storage_report.analyze()["history"] == 0
