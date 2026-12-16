import json
import sqlite3
from contextlib import closing

from test_history_space import TID, image_fixture
from test_history_space import homes as homes

from codex_auto import history_cli
from codexdeck_management import maintenance_backend as backend


def test_panel_history_round_trip_with_native_schema_fixture(homes, monkeypatch):
    image_fixture(homes)
    original = history_cli.plan
    monkeypatch.setattr(history_cli, "plan", lambda *a, **kw: original(
        *a, **{**kw, "hours": 0, "min_mib": 0}))

    def count(home):
        with closing(sqlite3.connect(home / "thread_history_1.sqlite")) as db:
            return db.execute("SELECT COUNT(*) FROM thread_items").fetchone()[0]

    def apply(op, **kw):
        plans = backend.preview([dict(op=op, home=str(homes[1]), **kw)])
        assert not plans[0]["issues"], plans
        result = backend.execute(json.loads(json.dumps(plans)))
        assert result[0]["state"] == "已完成", result
        return result[0]["result"]

    assert backend.preview([{"op": "history-stats"}])[0]["details"]["threads"][0]["copies"] == 3
    assert apply("prune-history")["targets"][0]["committed"]
    assert list(map(count, homes)) == [1, 0, 1]
    assert apply("restore-history", thread=TID)["committed"]
    assert list(map(count, homes)) == [1, 1, 1]
