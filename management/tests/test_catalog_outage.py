"""A transient catalog outage must not discard every available Home."""

from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock

import pytest
from test_rotation import THREAD, shared_rollout
from test_rotation import rotation as rotation

from codex_auto import local_server, runner
from codex_auto.homes import home_path
from codex_auto.quota_events import QuotaFailure
from codex_auto.rotation import RotationState

PEERS = list("bcdefg")


@pytest.fixture
def outage(rotation, monkeypatch):
    shared_rollout()
    for name in PEERS[2:]:
        folder = Path.home() / ".multicodex" / name
        folder.mkdir()
        (folder / "sessions").symlink_to(home_path(".codex") / "sessions")
    rotation.set_group("work", [".codex", *PEERS])
    monkeypatch.setattr(runner, "review_now", lambda *_: None)
    monkeypatch.setattr(runner, "_prepare_resume", Mock(return_value=True))
    monkeypatch.setattr(runner, "sync_preferences", lambda *_: None)
    monkeypatch.setattr(runner, "_recheck_rotation_members", Mock())
    monkeypatch.setattr(runner, "_record_exit_quota", lambda *_: None)
    calls = []

    def run(binary, args, home, **kwargs):
        calls.append(home.name)
        if len(calls) == 1:
            return runner.EXHAUSTED, QuotaFailure(
                THREAD, Path.home(), None, model="fixture", effort="persistent",
                interrupted_turn="old",
            )
        assert kwargs["resume_model"] == ("fixture", "persistent")
        assert kwargs["coordinator"].turn == "old"
        return 0, None

    monkeypatch.setattr(runner, "_run_session", run)
    return calls


def catalog(monkeypatch, respond):
    probes = []

    @contextmanager
    def session(binary, env, timeout, *, quiet):
        name = Path(env["CODEX_HOME"]).name
        probes.append(name)

        def request(number, method, params):
            assert method == "model/list" and quiet
            effort = respond(name, probes.count(name))
            return {"data": [{"model": "fixture", "supportedReasoningEfforts": [
                {"reasoningEffort": effort},
            ]}]}
        yield request

    monkeypatch.setattr(local_server, "probe_session", session)
    return probes


@pytest.mark.parametrize("recovers", [True, False])
def test_six_catalog_timeouts(rotation, outage, monkeypatch, recovers, capsys):
    def respond(name, attempt):
        if attempt == 1 or not recovers:
            raise TimeoutError("private details")
        return "persistent"

    probes = catalog(monkeypatch, respond)
    result = runner._rotate("/fixture", [], ".codex", "work", None)
    assert ("Persistent 能力未确认" in capsys.readouterr().err) is not recovers
    assert probes == PEERS + (["b"] if recovers else PEERS)
    assert outage == ([".codex", "b"] if recovers else [".codex"])
    assert result == (0 if recovers else runner.RESUME_FAILED)
    assert runner._prepare_resume.call_count == int(recovers)
    assert RotationState(rotation.path.parent).blocked == {".codex": None}
