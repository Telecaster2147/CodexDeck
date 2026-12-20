from datetime import datetime, timezone

from codex_auto.quota_events import TurnEvents

NOW = datetime.now(timezone.utc)


def opened():
    events = TurnEvents()
    events.client({"id": 1, "method": "thread/start"})
    thread = {"id": "main", "cwd": "/work"}
    events.server({"id": 1, "result": {"thread": thread}}, NOW)
    return events


def test_effective_execution_metadata():
    events = opened()
    def notify(method, **params):
        return events.server({"method": method, "params": {"threadId": "main", **params}}, NOW)

    settings = {"model": "selected", "reasoning_effort": "persistent"}
    params = {"threadId": "main", "model": "ignored", "collaborationMode": {"settings": settings}}
    events.client({"id": 2, "method": "turn/start", "params": params})
    turn = {"id": "current", "rootTurnId": "root", "status": "inProgress"}
    events.server({"id": 2, "result": {"turn": turn}}, NOW)
    events.client({"id": 3, "method": "thread/settings/update",
                   "params": {"threadId": "main", "effort": "low"}})
    events.server({"id": 3, "error": {"message": "rejected"}}, NOW)
    item = {"type": "sleep", "id": "nap"}
    notify("item/started", threadId="child", turnId="current", item=item)
    notify("item/started", turnId="old", item=item)
    assert not events.sleeping
    notify("item/started", turnId="current", item=item)
    notify("item/completed", turnId="current", item={**item, "id": "earlier"})
    assert events.sleeping
    notify("item/completed", turnId="current", item=item)
    assert not events.sleeping
    notify("item/started", turnId="current", item=item)
    failure = notify("error", turnId="current", willRetry=False,
                     error={"codexErrorInfo": "usageLimitExceeded"})
    assert (failure.model, failure.effort) == ("selected", "persistent")
    assert failure.sleeping and failure.root_turn_id == "root"


def test_late_settings_and_interrupt_do_not_override_current_turn():
    events = opened()
    params = {"threadId": "main"}
    events.client({"id": 2, "method": "turn/start",
                   "params": {**params, "turnTrigger": "daemon_recovery"}})
    turn = {"id": "new", "status": "inProgress"}
    events.server({"id": 2, "result": {"turn": turn}}, NOW)
    assert events.daemon_turn == "new"
    for key, effort in [(3, "low"), (4, "persistent")]:
        events.client({"id": key, "method": "thread/settings/update",
                       "params": {**params, "effort": effort}})
    for key in (4, 3):
        events.server({"id": key, "result": {}}, NOW)
    assert events.effort == "persistent"
    for tid in ("new", "old"):
        events.client({"method": "turn/interrupt", "params": {**params, "turnId": tid}})
    assert events.user_interrupt == "new"
