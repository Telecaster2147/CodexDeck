"""Codex 0.179 distinguishes gateway spend limits from account quotas."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from test_rotation import OBSERVED, THREAD

from codex_auto.quota_events import QuotaFailure, TurnEvents, logged_account_quota


@pytest.fixture
def foreground():
    events = TurnEvents()
    events.typed_terminal_errors = True
    events.client({"id": 1, "method": "thread/resume"})
    events.server({"id": 1, "result": {"thread": {"id": THREAD, "cwd": "/work"}}}, OBSERVED)

    def notify(method, **params):
        return events.server({"method": method, "params": {"threadId": THREAD, **params}}, OBSERVED)

    notify("turn/started", turn={"id": "active"})
    notify("thread/goal/updated", goal={"threadId": THREAD, "status": "active"})
    return events, notify


@pytest.mark.parametrize("category", ["gatewaySpendLimitExceeded", "gateway_spend_limit_exceeded"])
@pytest.mark.parametrize("notification", [True, False])
def test_gateway_guidance_beats_workspace_and_goal_fallbacks(foreground, category, notification):
    events, notify = foreground
    snapshot = {"rateLimits": {"rateLimitReachedType": "workspace_owner_usage_limit_reached"}}
    goal = {"threadId": THREAD, "status": "usageLimited"}
    assert notify("account/rateLimits/updated", **snapshot) is None
    assert notify("thread/goal/updated", goal=goal) is None
    error = {"codexErrorInfo": category, "message": "You've hit your usage limit. Ask your admin."}
    assert notify("error", error=error, turnId="unrelated", willRetry=False) is None
    assert not events.gateway_blocked
    if notification:
        assert notify("error", error=error, turnId="active", willRetry=False) is None
        assert events.gateway_blocked and not events.withhold
    assert notify("turn/completed", turn={"id": "active", "status": "failed", "error": error}) is None
    assert events.gateway_blocked and not events.withhold
    assert notify("account/rateLimits/updated", **snapshot) is None
    assert notify("thread/goal/updated", goal=goal) is None
    assert not events.rotating and not events.workspace_blocked
    notify("turn/started", turn={"id": "later"})
    error = {"codexErrorInfo": "usageLimitExceeded", "message": "Try again in 2 minutes."}
    assert notify("error", error=error, turnId="later", willRetry=False) == QuotaFailure(
        THREAD, Path("/work"), int(OBSERVED.timestamp()) + 120, interrupted_turn="later",
    )


@pytest.mark.parametrize("workspace", [True, False])
def test_untyped_goal_or_workspace_signal_still_rotates_on_completion(foreground, workspace):
    _, notify = foreground
    if workspace:
        assert notify("account/rateLimits/updated", rateLimits={"spendControlReached": True}) is None
    else:
        assert notify("thread/goal/updated", goal={"threadId": THREAD, "status": "usageLimited"}) is None
    assert notify("turn/completed", turn={"id": "active", "status": "failed"}) == QuotaFailure(
        THREAD, Path("/work"), None, workspace=workspace, interrupted_turn="active",
    )


def test_only_matching_persisted_account_error_can_confirm_log(tmp_path):
    with closing(sqlite3.connect(tmp_path / "thread_history_1.sqlite")) as db, db:
        db.execute("CREATE TABLE thread_turns(thread_id, turn_id, error_json)")
        message = "You've hit your usage limit. Ask your admin."
        for turn, category in (
            ("account", "usage_limit_exceeded"),
            ("gateway", "gateway_spend_limit_exceeded"),
        ):
            error = json.dumps({"codexErrorInfo": category, "message": message})
            db.execute("INSERT INTO thread_turns VALUES (?, ?, ?)", (THREAD, turn, error))
    assert logged_account_quota(tmp_path, THREAD, "account")
    assert not logged_account_quota(tmp_path, THREAD, "gateway")
    assert not logged_account_quota(tmp_path, "other", "account")
