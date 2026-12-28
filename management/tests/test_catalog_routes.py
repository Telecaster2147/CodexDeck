"""Cross-check local catalog evidence, retries, route changes and native readback."""

import json
from datetime import datetime, timezone

import pytest
from test_catalog_outage import PEERS, catalog
from test_catalog_outage import outage as outage
from test_rotation import rotation as rotation

from codex_auto import cli, runner
from codex_auto.homes import HOME_SETTING, home_path
from codex_auto.recovery_policy import RecoveryPolicy


def seed(name):
    (home_path(name) / "models_cache.json").write_text(json.dumps({
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "models": [{"slug": "fixture", "supported_reasoning_levels": [{"effort": "persistent"}]}],
    }))


@pytest.mark.parametrize("error", [TimeoutError, ConnectionError])
def test_target_cache_permits_only_exact_resume(rotation, outage, monkeypatch, error):
    seed("b")
    notes = []
    monkeypatch.setattr(runner, "log_note", lambda home, note: notes.append(note))
    monkeypatch.setattr(runner, "load_policy", lambda *_: RecoveryPolicy(allow_downgrade=True))

    def fail(*args):
        raise error("private detail")

    probes = catalog(monkeypatch, fail)
    original = runner._run_session

    def verify(binary, args, home, **kwargs):
        if home.name == "b":
            gate = kwargs["coordinator"]
            reply = dict(thread={"id": gate.thread}, cwd=str(gate.cwd), model="fixture")
            assert not gate.confirm(dict(reply, reasoningEffort="high"))
            assert gate.confirm(dict(reply, reasoningEffort="persistent"))
        return original(binary, args, home, **kwargs)

    monkeypatch.setattr(runner, "_run_session", verify)
    assert runner._rotate("/fixture", [], ".codex", "work", None) == 0
    assert probes == ["b"] and outage == [".codex", "b"]
    assert "private detail" not in str(notes) and "目标缓存" in str(notes)


def test_negative_answer_and_rejected_resume_are_final(rotation, outage, monkeypatch):
    seed("b")
    seed("c")

    def answer(name, attempt):
        if name == "c" or (name == "d" and attempt == 1):
            raise TimeoutError
        return "persistent" if name == "d" else "high"

    probes = catalog(monkeypatch, answer)
    original = runner._run_session

    def reject(binary, args, home, **kwargs):
        if home.name == "c":
            outage.append("c")
            raise runner.ResumeRejected("mismatch")
        return original(binary, args, home, **kwargs)

    monkeypatch.setattr(runner, "_run_session", reject)
    assert runner._rotate("/fixture", [], ".codex", "work", None) == 0
    assert probes == [*PEERS, "d"] and outage == [".codex", "c", "d"]
    assert runner._prepare_resume.call_count == 2


@pytest.mark.parametrize("change,expected", [
    ("preferred", "g"), ("removed", "c"), ("blocked", "c"), ("group-deleted", None),
])
def test_recheck_uses_live_routes(rotation, outage, monkeypatch, change, expected):
    def answer(name, attempt):
        if attempt == 1:
            if name == "g":
                if change == "preferred":
                    with cli.edit_settings(rotation.path.parent) as data:
                        data[HOME_SETTING] = "g"
                elif change == "removed":
                    rotation.set_group("work", [".codex", "c"])
                elif change == "blocked":
                    rotation.mark_blocked("b", None)
                else:
                    rotation.delete_group("work")
            raise TimeoutError
        return "persistent"

    probes = catalog(monkeypatch, answer)
    result = runner._rotate("/fixture", [], ".codex", "work", None)
    final = [expected] if expected else []
    assert result == (0 if expected else runner.EXHAUSTED)
    assert probes == PEERS + final and outage == [".codex"] + final
