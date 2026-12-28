import json
import sqlite3
from contextlib import closing

import pytest
from test_log_vacuum_schema import seed

from codexdeck_management import sessions
from codexdeck_management.session import log_preview


@pytest.mark.parametrize("argv", [
    ["storage", "-e"], ["--codex-home", ".", "storage"], ["vacuum-logs", "-e"],
    ["vacuum-logs", "--home", ".codex", "-e"],
    ["vacuum-logs", "--home", ".codex", "--expect", "invalid"],
    ["--codex-home", ".", "vacuum-logs", "--home", ".codex"],
])
def test_scope_and_confirmation_required(argv):
    with pytest.raises(SystemExit, match="2"):
        sessions.parse_command(argv)


def test_storage_cli_only_compacts_explicit_approved_target(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(log_preview, "MIN_FREE", 1)
    home = tmp_path / ".multicodex" / "west"
    home.mkdir(parents=True)
    path = home / log_preview.NAME
    seed(path)
    with closing(sqlite3.connect(path)) as db:
        db.execute("UPDATE logs SET feedback_log_body=zeroblob(300000)")
        db.commit()
        db.execute("UPDATE logs SET feedback_log_body='private'")
        db.commit()
    original = path.read_bytes()
    assert sessions.main(["storage", "--json"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["homes"] == 1 and summary["categories"]["logs"] > 0
    assert "private" not in str(summary) and str(tmp_path) not in str(summary)
    args = ["vacuum-logs", "--json", "--home", "west"]
    assert sessions.main(args) == 0
    row = json.loads(capsys.readouterr().out)
    assert summary["eligible_logs"] == 1 and summary["log_estimate"] == row["estimated_reclaim"]
    assert row["status"] == "ready" and row["home"] == "west"
    assert sessions.main([*args, "-e", "--expect", "0"*64]) == 2
    assert json.loads(capsys.readouterr().out)["error"] == "changed"
    assert sessions.main([*args[:-1], "../west"]) == 2
    assert json.loads(capsys.readouterr().out)["error"] == "unsafe"
    assert path.read_bytes() == original
    assert sessions.main([*args, "-e", "--expect", row["token"]]) == 0
    assert json.loads(capsys.readouterr().out)["saved"] > 0
    assert sessions.main([*args, "-e", "--expect", row["token"]]) == 2
    assert json.loads(capsys.readouterr().out)["error"] == "small"
    assert sessions.main(["storage"]) == 0
    text = capsys.readouterr().out
    assert "未达压缩阈值" in text and "满足压缩条件的日志库 0 个" in text
