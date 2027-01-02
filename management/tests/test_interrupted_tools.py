"""Only a terminal receipt for the same native call resolves an external action."""

import pytest
from test_rotation_progress import OBSERVED, notify, open_thread, quota

from codex_auto.quota_events import TurnEvents

CALL = {"type": "mcpToolCall", "id": "upload", "status": "inProgress"}
APPROVAL = {"id": 1, "method": "item/commandExecution/requestApproval",
            "params": {"threadId": "main", "turnId": "live", "itemId": "command"}}


def live():
    events = TurnEvents()
    open_thread(events)
    notify(events, "turn/started", turn={"id": "live"})
    return events


def test_server_request_id_cannot_consume_an_unrelated_resume():
    events = TurnEvents()
    events.client({"id": 1, "method": "thread/resume", "params": {"threadId": "main"}})
    events.server({**APPROVAL, "params": {"threadId": "other", "turnId": "live"}}, OBSERVED)
    events.client({"id": 1, "result": {"decision": "decline"}})
    events.server({"id": 1, "result": {"thread": {"id": "main", "cwd": "/work"}}}, OBSERVED)
    assert events.active[0] == "main"
    notify(events, "turn/started", turn={"id": "live"})
    assert not quota(events).progressed


@pytest.mark.parametrize("method", ["item/commandExecution/requestApproval", "item/fileChange/requestApproval",
                                    "item/permissions/requestApproval", "item/tool/requestUserInput",
                                    "mcpServer/elicitation/request"])
def test_pending_request_keeps_the_native_prompt(method):
    events = live()
    events.server({**APPROVAL, "method": method}, OBSERVED)
    notify(events, "serverRequest/resolved", thread="other", requestId=1)
    assert quota(events) is None
    assert not events.withhold and not events.rotating


def test_mcp_progress_and_unrelated_receipts_do_not_authorize_replay():
    events = live()
    notify(events, "item/started", turnId="live", item={**CALL, "arguments": {"private": True}})
    notify(events, "item/mcpToolCall/progress", turnId="live", itemId="upload", message="private")
    done = {**CALL, "status": "completed"}
    notify(events, "item/completed", thread="child", turnId="live", item=done)
    notify(events, "item/completed", turnId="old", item=done)
    assert not events.progressed
    assert quota(events, thread="child") is None
    assert quota(events) is None
    assert not events.withhold and not events.rotating
    assert "private" not in repr(vars(events))


def test_confirmed_mcp_call_counts_as_progress():
    events = live()
    notify(events, "item/started", turnId="live", item=CALL)
    notify(events, "item/completed", turnId="live", item={**CALL, "status": "completed"})
    assert quota(events).progressed


def test_resolved_approval_does_not_block_rotation():
    events = live()
    events.server(APPROVAL, OBSERVED)
    events.client({"id": 1, "result": {"decision": "decline"}})
    assert events.pending_interaction
    notify(events, "serverRequest/resolved", requestId=1)
    assert not quota(events).progressed


def test_failed_call_is_terminal_without_rearming_rotation():
    events = live()
    notify(events, "item/started", turnId="live", item=CALL)
    notify(events, "item/completed", turnId="live", item={**CALL, "status": "failed"})
    assert not quota(events).progressed


def test_unresolved_snapshot_warns_once_and_does_not_block_a_new_turn():
    events = TurnEvents()
    open_thread(events, turns=[{"id": "live", "status": "inProgress", "items": [CALL]}])
    assert quota(events) is None and events.warn_interaction
    assert notify(events, "turn/completed", turn={
        "id": "live", "status": "failed", "error": {"codexErrorInfo": "usageLimitExceeded"},
    }) is None
    assert not events.warn_interaction and not events.rotating
    notify(events, "turn/started", turn={"id": "next"})
    assert quota(events, "next").interrupted_turn == "next"


@pytest.mark.parametrize("thread", ["main", "other"])
def test_inbound_request_during_resume_does_not_acknowledge_or_restart(thread):
    from codex_auto.resume_goal import ResumeGoal

    goal = ResumeGoal("main", "live")
    goal.automatic = True
    goal.client({"id": 1, "method": "thread/resume", "params": {"threadId": "main"}})
    request = {**APPROVAL, "params": {**APPROVAL["params"], "threadId": thread}}
    assert goal.server(request) == (request, None)
    assert not goal.rejected and goal.resume_id == 1
    goal.server({"id": 1, "result": {"thread": {"id": "main", "status": {"type": "idle"}}}})
    assert goal.resumed
    goal.client({"id": 2, "method": "thread/goal/get", "params": {"threadId": "main"}})
    _, lookup = goal.server({"id": 2, "result": {"goal": None}})
    assert bool(lookup) == (thread == "other")
