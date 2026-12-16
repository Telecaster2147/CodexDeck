from unittest.mock import Mock

from test_late_handoff import tree as tree

from codex_auto import child_review


def test_history_only_silent_unless_loaded_and_active(tree, monkeypatch):
    old, _, parent, child, leaf, turn = tree
    turn(old, "old", "inProgress", None, ordinal=2)
    monkeypatch.setattr(child_review, "log_note", Mock())
    channel = Mock()
    channel.loaded.return_value = set()
    assert not child_review.review(old, parent, 100, channel).text
    assert not child_review.review(old, parent, 100).text
    channel.request.assert_not_called()
    channel.loaded.return_value = {leaf}
    channel.request.side_effect = [
        {"thread": {"id": leaf, "parentThreadId": child, "path": str(old / "sessions" / leaf),
                    "status": {"type": "idle"}}},
        {"data": [{"id": "old", "status": "inProgress"}]},
    ]
    assert not child_review.review(old, parent, 100, channel).text
    assert channel.request.call_count == 2


def test_only_current_unresolved_or_uncollected_results_are_reported(tree, monkeypatch):
    old, _, parent, _, leaf, turn = tree
    monkeypatch.setattr(child_review, "log_note", Mock())
    failed = child_review.review(old, parent, 100)
    assert failed.reported == {(leaf, "first")}
    assert not child_review.review(old, parent, 101).text
    activity = Mock()
    pair = {(leaf, "new")}
    activity.snapshot.return_value = (pair, set())
    turn(old, "new", "inProgress", None, ordinal=2)
    assert "未确认停止：" in child_review.review(old, parent, 100, activity=activity).text
    turn(old, "new", "completed", 102, ordinal=3)
    assert "已完成：" in child_review.review(old, parent, 100, activity=activity).text
    activity.snapshot.return_value = (pair, pair)
    assert not child_review.review(old, parent, 100, activity=activity).text
