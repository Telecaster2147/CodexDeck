import json
import sqlite3
import time
from contextlib import closing
from unittest.mock import Mock
from uuid import uuid4

from codex_auto import handoff


def test_only_fresh_direct_shared_quota_stops_are_reported_once(tmp_path, monkeypatch):
    parent, child, sibling = (str(uuid4()) for _ in range(3))
    old, new = tmp_path / "before", tmp_path / "after"
    (old / "sessions").mkdir(parents=True)
    new.mkdir()
    (new / "sessions").symlink_to(old / "sessions")
    file = old / "sessions/rollout-test.jsonl"
    file.touch()
    now = int(time.time())
    error = json.dumps({"codexErrorInfo": "usageLimitExceeded"})
    for home in (old, new):
        with closing(sqlite3.connect(home / "state_5.sqlite")) as db, db:
            db.execute("CREATE TABLE threads(id,rollout_path,thread_source,history_mode,archived,updated_at)")
            db.execute("CREATE TABLE thread_spawn_edges(parent_thread_id,child_thread_id,status)")
            for tid in (child, sibling):
                db.execute("INSERT INTO threads VALUES(?,?,'subagent','paginated',0,?)", (tid, str(file), now))
                db.execute("INSERT INTO thread_spawn_edges VALUES(?,?,'open')",
                           (parent if tid == child else str(uuid4()), tid))
        with closing(sqlite3.connect(home / "thread_history_1.sqlite")) as db, db:
            db.execute("CREATE TABLE thread_turns(thread_id,turn_id,status,completed_at,error_json,rollout_ordinal)")
            for tid in (child, sibling):
                db.execute("INSERT INTO thread_turns VALUES(?,'turn',?,?,?,1)",
                           (tid, "failed" if home == old else "inProgress", now, error))

    monkeypatch.setattr(handoff, "log_note", Mock())
    repair = Mock(return_value=True)
    check = handoff.Handoff(old, new, parent, repair)
    assert not handoff.late_stops(old, new, parent, now + 1)
    message = check.poll("parent-turn")
    assert message["method"] == "turn/steer"
    assert message["params"]["threadId"] == parent
    assert message["params"]["expectedTurnId"] == "parent-turn"
    assert child in str(message) and sibling not in str(message)
    assert check.poll("parent-turn") is None
    repair.assert_called_once()
    with closing(sqlite3.connect(new / "thread_history_1.sqlite")) as db, db:
        db.execute("INSERT INTO thread_turns VALUES(?,'other','inProgress',NULL,NULL,2)", (child,))
    assert not handoff.late_stops(old, new, parent, now)
    assert handoff.Handoff(new, old, parent, repair).poll("turn") is None


def test_before_resume_grace_pins_thread_parent_and_turn_and_keeps_unknown(tmp_path, monkeypatch):
    parent, child, finished, changed, conflict = (str(uuid4()) for _ in range(5))
    path = tmp_path/"rollout"
    path.touch()
    candidates = [(tid, parent, path, "current", "inProgress")
                  for tid in (child, finished, changed, conflict)]
    monkeypatch.setattr(handoff, "_candidates", lambda *_: candidates)
    interrupted = []

    def request(number, method, params):
        tid = params["threadId"]
        if method == "thread/read":
            return {"thread": {"id": tid, "parentThreadId": parent if tid != conflict else "other",
                               "status": {"type": "active"}, "path": str(path)}}
        if method == "thread/turns/list":
            status = "completed" if tid == finished else (
                "interrupted" if tid in interrupted else "inProgress"
            )
            return {"data": [{"id": "new" if tid == changed else "current", "status": status}]}
        assert method == "turn/interrupt" and params["turnId"] == "current"
        interrupted.append(tid)
        return {}

    result = handoff.settle_children(tmp_path, parent, 0, request, grace=0)
    assert result == {child: "已中断", finished: "已完成", changed: "未确认停止", conflict: "未确认停止"}
    assert interrupted == [child]
    assert "不得重复启动" in handoff.receipt(result)
    assert all(value == "未确认停止" for value in
               handoff.settle_children(tmp_path, parent, 0, None).values())


def test_handoff_before_target_preparation_and_reopen(tmp_path, monkeypatch):
    from codex_auto import runner
    from codex_auto.quota_events import QuotaFailure
    from codex_auto.rotation import RotationState

    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path/".codex").mkdir()
    (tmp_path/".multicodex/next").mkdir(parents=True)
    state = RotationState(tmp_path)
    state.set_group("work", [".codex", "next"])
    state.select("work")
    monkeypatch.setattr(runner, "RotationState", lambda: state)
    monkeypatch.setattr(runner, "log_note", Mock())
    monkeypatch.setattr(runner, "_record_exit_quota", Mock())
    monkeypatch.setattr(runner, "_resume_args", lambda *_: ["resume", "parent"])
    calls = []

    def session(binary, args, home, **kwargs):
        calls.append(home.name)
        if home.name == ".codex":
            return 3, QuotaFailure("parent", tmp_path, None)
        assert kwargs["child_report"].text == "已中断"
        return 0, None

    def settle(*_):
        calls.append("settled")
        return runner.Review("已中断", frozenset(), 100)

    monkeypatch.setattr(runner, "_run_session", session)
    monkeypatch.setattr(runner, "review_now", settle)
    monkeypatch.setattr(runner, "_prepare_resume", lambda *a, **kw: not calls.append("indexed"))
    assert runner.run_rotation("fixture", [], ".codex", "work") == 0
    assert calls == [".codex", "settled", "indexed", "next"]
    calls.clear()
    state.clear_block(".codex")
    state.mark_blocked("next", None)
    monkeypatch.setattr(runner, "_recheck_rotation_members", lambda *_: set())
    assert runner.run_rotation("fixture", [], ".codex", "work") == runner.EXHAUSTED
    assert calls == [".codex"]


def test_interrupted_turn_history_requires_consistent_progress():
    from codexdeck_management.sessions import extends_history

    state = "thread_history_projection_state"
    layout = {
        "thread_turns": ("turn_id", "status", "completed_at", "rollout_end_byte_offset", "rollout_end_ordinal"),
        state: ("next_rollout_byte_offset", "next_rollout_ordinal"),
    }
    before = {"thread_turns": {("t",): ("t", "inProgress", None, None, None)}, state: {(): (30, 2)}}
    later = {"thread_turns": {("t",): ("t", "interrupted", 10, 80, 4)}, state: {(): (90, 5)}}
    assert extends_history(before, later, layout)
    assert not extends_history(later, before, layout)
    later[state][()] = (50, 4)
    assert not extends_history(before, later, layout)
