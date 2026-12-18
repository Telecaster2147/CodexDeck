from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

from codex_auto import project_trust, runner


def test_shared_resume_scans_once_but_checks_each_new_attempt(tmp_path, monkeypatch):
    first, second = tmp_path / "a", tmp_path / "b"
    root = first / "sessions"
    root.mkdir(parents=True)
    second.mkdir()
    (second / "sessions").symlink_to(root)
    tid = str(uuid4())
    (root / f"rollout-first-{tid}.jsonl").touch()
    failure = runner.QuotaFailure(tid, tmp_path, None)
    calls = []
    original = Path.rglob

    def scan(path, pattern):
        calls.append(path)
        return original(path, pattern)

    monkeypatch.setattr(Path, "rglob", scan)
    assert runner._resume_args(failure, first, second)[-1] == tid
    assert calls == [root]
    (root / f"rollout-duplicate-{tid}.jsonl").touch()
    assert runner._resume_args(failure, first, second) is None


def test_duplicate_projects_resolve_once_and_new_denial_wins(tmp_path, monkeypatch):
    project = tmp_path / "workspace"
    project.mkdir()
    target = tmp_path / "target"
    homes = [tmp_path / "a", tmp_path / "b", target]
    configs = {p: {str(project): {"trust_level": "trusted"}} for p in homes}
    configs[target] = {}
    write = Mock()
    monkeypatch.setattr(project_trust, "list_homes", lambda: homes)
    monkeypatch.setattr(project_trust, "home_path", lambda p: p)
    monkeypatch.setattr(project_trust, "_local_projects", configs.get)
    monkeypatch.setattr(project_trust, "_write_approvals", write)
    original = Path.resolve
    resolved = []

    def resolve(p, *args, **kwargs):
        resolved.append(p)
        return original(p, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)
    project_trust.sync_project_trust("fixture")
    assert resolved.count(project) == 1
    write.assert_called_once_with("fixture", target, [project])
    configs[homes[1]][str(tmp_path)] = {"trust_level": "untrusted"}
    project_trust.sync_project_trust("fixture")
    assert write.call_count == 1
