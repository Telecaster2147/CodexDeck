from pathlib import Path

import pytest
from test_rotation import OBSERVED, THREAD

from codex_auto.quota_events import TurnEvents
from codex_auto.recovery_policy import RecoveryPolicy
from codex_auto.resume_coordinator import ResumeCoordinator


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_AUTO_DIR", str(tmp_path))


def update(**settings):
    return {"method": "thread/settings/updated",
            "params": {"threadId": THREAD, "threadSettings": settings}}


def opened(**settings):
    return {"thread": {"id": THREAD, "cwd": "/work", "status": {"type": "idle"}},
            "model": "model", "reasoningEffort": "persistent", **settings}


def coordinator(**permissions):
    return ResumeCoordinator(THREAD, "old", "model", RecoveryPolicy(),
                             cwd=Path("/work"), permissions=permissions)


@pytest.mark.parametrize("effort", ["high", "persistent"])
def test_snapshot_and_partial_updates(effort):
    events = TurnEvents()
    events.client({"id": 1, "method": "thread/start", "params": {}})
    events.server({"id": 1, "result": opened(
        reasoningEffort=effort, approvalPolicy="on-request", approvalsReviewer="user",
        sandbox={"type": "readOnly"}, activePermissionProfile={"id": "old"},
    )}, OBSERVED)
    events.server(update(sandboxPolicy={"type": "workspaceWrite"}), OBSERVED)
    events.server(update(activePermissionProfile=None), OBSERVED)
    failure = events._failure(THREAD, Path("/work"), None)
    assert failure.permissions == {
        "approvalPolicy": "on-request", "approvalsReviewer": "user",
        "sandbox": {"type": "workspaceWrite"}, "activePermissionProfile": None,
    }
    events.client({"id": 2, "method": "thread/resume", "params": {"threadId": THREAD}})
    events.server({"id": 2, "result": opened()}, OBSERVED)
    assert not events.permissions


@pytest.mark.parametrize("change", [
    {"approvalsReviewer": "auto_review"}, {"approvalsReviewer": None},
    {"cwd": None}, {"cwd": "/other"}, {"sandboxPolicy": {"type": "dangerFullAccess"}},
])
def test_drift_after_readback_refuses_even_if_other_fields_omitted(change):
    expected = {"approvalsReviewer": "user", "sandbox": {"type": "readOnly"}}
    gate = coordinator(**expected)
    assert gate.confirm(opened(**expected))
    gate.observe(update(**change))
    assert not gate.authorize({"id": "old", "status": "failed"})


@pytest.mark.parametrize("invalid", [
    {"approvalPolicy": None}, {"approvalPolicy": "future"},
    {"approvalsReviewer": "future"}, {"sandbox": {}},
])
def test_unknown_permissions_are_not_proof_even_if_equal(invalid):
    assert not coordinator(**invalid).confirm(opened(**invalid))


def test_old_protocol_and_partial_notification():
    assert coordinator().confirm(opened())
    gate = coordinator(approvalsReviewer="guardian_subagent")
    assert not gate.confirm(opened())
    assert gate.confirm(opened(approvalsReviewer="guardian_subagent"))
    gate.observe(update(model="model"))
    assert gate.authorize({"id": "old", "status": "failed"})


@pytest.mark.parametrize("cwd", [None, "", "/other"])
def test_source_and_target_directory_must_agree_with_thread(cwd):
    assert not coordinator(cwd=cwd).confirm(opened())
    assert not coordinator().confirm(opened(cwd=cwd))


def test_new_permission_evidence_is_retained_between_partial_updates():
    gate = coordinator()
    assert gate.confirm(opened())
    gate.observe(update(approvalsReviewer="user"))
    gate.observe(update(approvalsReviewer="auto_review"))
    assert not gate.authorize({"id": "old", "status": "failed"})
