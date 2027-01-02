"""A slow RPC may reveal a child failure before history has caught up."""

from unittest.mock import Mock

import pytest
from test_late_handoff import tree as tree

from codex_auto import child_review, handoff


@pytest.mark.parametrize("outcome", ["quota", "changed", "delivered"])
def test_child_changes_during_source_review(tree, monkeypatch, outcome):
    old, new, parent, child, leaf, insert = tree
    insert(old, "live", "inProgress", None, ordinal=2)
    insert(new, "live", "inProgress", None, ordinal=2)
    monkeypatch.setattr(child_review, "log_note", Mock())
    activity = Mock()
    pair = {(leaf, "live")}
    activity.snapshot.return_value = pair, set()
    channel = Mock()
    channel.loaded.return_value = {leaf}

    def request(_, method, params):
        assert params["threadId"] == leaf
        if method == "thread/read":
            return {"thread": {"id": leaf, "parentThreadId": child, "path": str(old / "sessions" / leaf),
                               "status": {"type": "active"}}}
        assert method == "thread/turns/list", "must not interrupt another turn"
        if outcome == "changed":
            return {"data": [{"id": "replacement", "status": "inProgress"}]}
        if outcome == "delivered":
            activity.snapshot.return_value = pair, pair
            return {"data": [{"id": "live", "status": "completed"}]}
        return {"data": [{"id": "live", "status": "failed",
                          "error": {"codexErrorInfo": "usageLimitExceeded"}}]}

    channel.request.side_effect = request
    result = child_review.review(old, parent, 100, channel, activity)
    assert channel.request.call_count == 2
    if outcome == "quota":
        assert result.reported == pair
        insert(old, "live", completed=103, ordinal=3)
        repair = Mock(return_value=True)
        monitor = handoff.Handoff(old, new, parent, repair, since=100, reported=result.reported)
        assert monitor.poll("main") is None
        repair.assert_not_called()
    elif outcome == "changed":
        assert "未确认停止" in result.text and not result.reported
    else:
        assert not result.text and not result.reported
