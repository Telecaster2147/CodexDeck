"""A continuation must use the permissions of the interrupted turn."""

import pytest
from test_rotation_progress import OBSERVED, notify, quota

from codex_auto.quota_events import TurnEvents


def opened():
    events = TurnEvents()
    events.client({"id": 1, "method": "thread/start", "params": {}})
    events.server({"id": 1, "result": {
        "thread": {"id": "main", "cwd": "/work"}, "approvalPolicy": "on-request",
        "approvalsReviewer": "auto_review", "sandbox": {"type": "workspaceWrite"},
    }}, OBSERVED)
    return events


@pytest.mark.parametrize("outcome", ["accepted", "rejected", "superseded", "null"])
def test_turn_overrides_require_success_and_respect_later_evidence(outcome):
    events = opened()
    fields = {"approvalPolicy": "untrusted", "approvalsReviewer": "user",
              "sandboxPolicy": {"type": "readOnly"}, "cwd": "/other"}
    if outcome == "null":
        fields = dict.fromkeys(fields)
    events.client({"id": 2, "method": "turn/start", "params": {"threadId": "main", **fields}})
    if outcome == "superseded":
        notify(events, "thread/settings/updated", threadSettings={"approvalPolicy": "never"})
    if outcome == "rejected":
        events.server({"id": 2, "error": {"code": -1}}, OBSERVED)
        notify(events, "turn/started", turn={"id": "live"})
    else:
        turn = {"id": "live", "status": "inProgress"}
        events.server({"id": 2, "result": {"turn": turn}}, OBSERVED)
    failure = quota(events)
    if outcome in ("accepted", "superseded"):
        assert failure.permissions == {
            "approvalPolicy": "never" if outcome == "superseded" else "untrusted",
            "approvalsReviewer": "user", "sandbox": {"type": "readOnly"}, "cwd": "/other",
        }
    else:
        assert failure.permissions == {
            "approvalPolicy": "on-request",
            "approvalsReviewer": "auto_review", "sandbox": {"type": "workspaceWrite"},
        }


def test_unacknowledged_permission_drift_blocks_a_handoff():
    events = opened()
    events.client({"id": 2, "method": "turn/start", "params": {
        "threadId": "main", "approvalsReviewer": "user", "input": [{"text": "private"}],
    }})
    notify(events, "turn/started", turn={"id": "live"})
    assert quota(events) is None
    assert events.warn_interaction
    assert "private" not in repr(events.pending)
    notify(events, "thread/settings/updated", threadSettings={"approvalsReviewer": "user"})
    assert quota(events).permissions["approvalsReviewer"] == "user"
