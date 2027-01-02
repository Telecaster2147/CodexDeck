"""Switching foreground threads must not discard prior safety checks."""

import pytest
from test_interrupted_tools import CALL
from test_rotation_progress import notify, open_thread, quota
from test_turn_permission_overrides import opened


def parked():
    events = opened()
    notify(events, "thread/settings/updated", threadSettings={"model": "m", "reasoningEffort": "persistent"})
    notify(events, "turn/started", turn={"id": "live"})
    notify(events, "item/started", turnId="live", item=CALL)
    open_thread(events, "other")
    return events


def select(events):
    events.client({"id": 6, "method": "turn/steer",
                   "params": {"threadId": "main", "expectedTurnId": "live"}})


@pytest.mark.parametrize("finished", [False, True])
def test_steer_reselects_own_tools_and_permissions(finished):
    events = parked()
    assert not events.pending_interaction
    notify(events, "thread/settings/updated", threadSettings={"approvalsReviewer": "user"})
    assert quota(events) is None
    if finished:
        notify(events, "item/completed", turnId="live", item={**CALL, "status": "completed"})
    assert events.active[0] == "other"
    select(events)
    if not finished:
        assert quota(events) is None
        assert events.warn_interaction
    else:
        failure = quota(events)
        assert failure.permissions["approvalsReviewer"] == "user"
        assert (failure.model, failure.effort) == ("m", "persistent")
        assert not failure.progressed


def test_new_turn_does_not_inherit_an_old_background_call():
    events = parked()
    notify(events, "turn/started", turn={"id": "new"})
    select(events)
    assert quota(events) is None
    assert quota(events, "new").interrupted_turn == "new"



def test_parked_main_threads_are_bounded_per_connection():
    events = parked()
    for index in range(70):
        open_thread(events, str(index))
    assert len(events.parked) == 64
    assert len(events.open_threads) == 65
    assert "main" not in events.parked
    assert events.active[0] == "69"
