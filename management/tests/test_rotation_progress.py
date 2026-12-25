from datetime import datetime

import pytest

from codex_auto.quota_events import LoggedQuota, TurnEvents

OBSERVED = datetime(2026, 12, 25, 12)


def notify(events, method, *, thread="main", **fields):
    return events.server({"method": method, "params": {"threadId": thread, **fields}}, OBSERVED)


def open_thread(events, thread="main", turns=()):
    events.client({"id": 1, "method": "thread/resume", "params": {"threadId": thread}})
    events.server({
        "id": 1, "result": {"thread": {"id": thread, "cwd": "/work", "turns": turns}},
    }, OBSERVED)


def quota(events, turn="live", thread="main"):
    return notify(
        events, "error", thread=thread, turnId=turn, willRetry=False,
        error={"codexErrorInfo": "usageLimitExceeded"},
    )


@pytest.mark.parametrize("method,fields", [
    ("item/agentMessage/delta", {"itemId": "answer", "delta": "Working"}),
    ("item/reasoning/summaryTextDelta", {"itemId": "thought", "delta": "Checking"}),
    ("item/completed", {"item": {"id": "answer", "type": "agentMessage", "text": "Working"}}),
    ("item/completed", {"item": {
        "id": "command", "type": "commandExecution", "status": "completed", "source": "agent",
    }}),
])
@pytest.mark.parametrize("acknowledgement", ["rpc", "notification"])
def test_live_model_output_counts_after_start(method, fields, acknowledgement):
    events = TurnEvents()
    open_thread(events)
    turn = {"id": "live", "status": "inProgress"}
    if acknowledgement == "rpc":
        events.client({"id": 2, "method": "turn/start", "params": {"threadId": "main"}})
        events.server({"id": 2, "result": {"turn": turn}}, OBSERVED)
    else:
        notify(events, "turn/started", turn=turn)
    assert not events.progressed
    notify(events, method, turnId="live", **fields)
    assert events.progressed
    assert quota(events).progressed


@pytest.mark.parametrize("replayed_start", [False, True])
def test_historical_turns_and_unrelated_items_do_not_advance_an_immediate_failure(replayed_start):
    events = TurnEvents()
    answer = {"id": "answer", "type": "agentMessage", "text": "Earlier work"}
    open_thread(events, turns=[{"id": "old", "status": "inProgress", "items": [answer]}])
    if replayed_start:
        notify(events, "turn/started", turn={"id": "old"})
    notify(events, "item/completed", turnId="old", item=answer)
    notify(events, "turn/completed", turn={"id": "old", "status": "completed", "items": [answer]})
    notify(events, "turn/started", turn={"id": "live"})
    notify(events, "item/completed", thread="child", turnId="live", item=answer)
    notify(events, "item/completed", turnId="old", item=answer)
    notify(events, "item/agentMessage/delta", turnId="live", itemId="empty", delta=" ")
    notify(events, "item/completed", turnId="live", item={
        "id": "shell", "type": "commandExecution", "status": "completed", "source": "userShell",
    })
    notify(events, "item/completed", turnId="live", item={"id": "prompt", "type": "userMessage"})
    notify(events, "item/completed", turnId="live", item={
        "id": "call", "type": "collabAgentToolCall", "senderThreadId": "child",
        "status": "completed",
    })
    notify(events, "turn/completed", turn={"id": "live", "status": "completed"})
    notify(events, "turn/started", turn={"id": "later"})
    assert not quota(events, turn="later").progressed


@pytest.mark.parametrize("logged_quota", [False, True])
def test_finished_turn_items_only_count_after_nonquota_completion(logged_quota):
    events = TurnEvents(
        logged_failure=lambda *_: LoggedQuota(None, False) if logged_quota else None,
    )
    open_thread(events)
    notify(events, "turn/started", turn={"id": "live"})
    failure = notify(events, "turn/completed", turn={
        "id": "live", "status": "completed",
        "items": [{"id": "thought", "type": "reasoning", "summary": ["Checked state"]}],
    })
    if logged_quota:
        assert not failure.progressed
    else:
        assert failure is None
        notify(events, "turn/started", turn={"id": "later"})
        assert quota(events, turn="later").progressed


def test_model_output_from_a_previous_thread_does_not_rearm_rotation():
    events = TurnEvents()
    open_thread(events)
    notify(events, "turn/started", turn={"id": "live"})
    notify(events, "item/agentMessage/delta", turnId="live", itemId="answer", delta="Working")
    assert events.progressed
    open_thread(events, thread="other")
    notify(events, "turn/started", thread="other", turn={"id": "new"})
    assert not quota(events, turn="new", thread="other").progressed
