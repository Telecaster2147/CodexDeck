from pathlib import Path
from unittest.mock import Mock

import pytest
from test_rotation import THREAD, shared_rollout
from test_rotation import rotation as rotation

from codex_auto import runner
from codex_auto.model_probe import Support
from codex_auto.quota_events import QuotaFailure
from codex_auto.recovery_policy import RecoveryPolicy


@pytest.mark.parametrize("condition", ["unsupported", "disabled", "sleep", "no-turn", "later"])
def test_rotation_checks_candidates_before_preparing(rotation, monkeypatch, condition):
    shared_rollout()
    calls = []

    def run(binary, args, home, **kwargs):
        calls.append(home.name)
        if len(calls) == 1:
            return runner.EXHAUSTED, QuotaFailure(
                THREAD, Path.home(), None, model="model", effort="persistent",
                interrupted_turn=None if condition == "no-turn" else "previous",
                sleeping=condition == "sleep",
            )
        assert kwargs["resume_model"] == ("model", "persistent")
        assert kwargs["coordinator"].turn == "previous"
        return 0, None

    prepared = Mock(return_value=True)
    monkeypatch.setattr(runner, "_run_session", run)
    monkeypatch.setattr(runner, "_prepare_resume", prepared)
    monkeypatch.setattr(runner, "_recheck_rotation_members", lambda *_: set())
    monkeypatch.setattr(runner, "load_policy", lambda *_: RecoveryPolicy(
        resume_persistent=condition != "disabled", review_children=False,
    ))
    def probe(_, env, *args):
        if condition == "later" and Path(env["CODEX_HOME"]).name == "c":
            return Support.YES
        return Support.NO

    monkeypatch.setattr(runner, "resume_model_support", probe)
    result = runner.run_rotation("/fixture", [], ".codex", "work")
    if condition == "later":
        assert calls == [".codex", "c"] and result == 0
        prepared.assert_called_once()
    else:
        assert calls == [".codex"] and result == runner.RESUME_FAILED
        prepared.assert_not_called()
