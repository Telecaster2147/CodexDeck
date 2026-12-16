import json
import subprocess
from contextlib import contextmanager

import pytest

from codex_auto import project_trust


@pytest.mark.parametrize(
    ("source_trust", "target_trust", "managed_trust", "writes"),
    [
        ("trusted", None, None, True),
        (None, None, None, False),
        ("untrusted", None, None, False),
        ("trusted", "untrusted", None, False),
        ("trusted", None, "untrusted", False),
        ("trusted", "trusted", None, False),
    ],
)
def test_rotation_inherits_only_an_existing_local_approval(
    tmp_path, monkeypatch, source_trust, target_trust, managed_trust, writes
):
    source, destination = tmp_path / "source", tmp_path / "target"
    repo = tmp_path / 'repo.with "quotes"'
    cwd = repo / "src"
    for directory in (source, destination, cwd):
        directory.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    for home, trust in ((source, source_trust), (destination, target_trust)):
        if trust:
            (home / "config.toml").write_text(
                f"[projects.{json.dumps(str(repo))}]\ntrust_level = {json.dumps(trust)}\n"
            )

    written = []

    @contextmanager
    def probe(binary, env, timeout):
        def request(request_id, method, params):
            if method == "config/read":
                assert params == {"cwd": str(cwd), "includeLayers": True}
                same_source = env["CODEX_HOME"] == str(source)
                trust = source_trust if same_source else managed_trust
                return {
                    "config": {"projects": {str(repo): {"trust_level": trust}} if trust else {}},
                    "layers": [
                        {
                            "name": {"type": "user", "file": str(destination / "config.toml")},
                            "version": "version-read-from-native",
                        }
                    ],
                }
            assert env["CODEX_HOME"] == str(destination)
            assert method == "config/value/write"
            written.append(params)
            return {"status": "ok"}

        yield request

    monkeypatch.setattr(project_trust, "probe_session", probe)
    project_trust.carry_project_trust("/fixture", source, destination, cwd)
    assert written == (
        [
            {
                "keyPath": f"projects.{json.dumps(str(repo))}.trust_level",
                "value": "trusted",
                "mergeStrategy": "replace",
                "filePath": str(destination / "config.toml"),
                "expectedVersion": "version-read-from-native",
            }
        ]
        if writes
        else []
    )


def test_bridge_applies_startup_trust_before_forwarding_native_check(tmp_path, monkeypatch):
    import sys

    from websockets.sync.client import unix_connect

    from codex_auto.local_server import native_server

    monkeypatch.setenv("HOME", str(tmp_path))
    backend = tmp_path / "native"
    expected = tmp_path / "checked"
    backend.write_text(
        f"#!{sys.executable}\n"
        "import json, pathlib, sys\n"
        "for line in sys.stdin:\n"
        "    message = json.loads(line)\n"
        f"    assert pathlib.Path({str(expected)!r}).exists() == (message['id'] != 'ordinary')\n"
        "    print(line, end='', flush=True)\n"
    )
    backend.chmod(0o700)
    calls = []

    def trust(cwd):
        calls.append(cwd)
        expected.touch()

    with native_server(str(backend), {"CODEX_HOME": str(tmp_path)}, before_trust_check=trust) as (
        sock,
        _,
    ):
        with unix_connect(sock, uri="ws://localhost") as conn:
            for request_id in ("ordinary", "tui-project-trust-read-example"):
                conn.send(
                    json.dumps(
                        {
                            "id": request_id,
                            "method": "config/read",
                            "params": {"cwd": str(tmp_path / "selected"), "includeLayers": True},
                        }
                    )
                )
                assert json.loads(conn.recv(timeout=3))["id"] == request_id
    assert calls == [tmp_path / "selected"]


def test_sync_shares_approvals_across_all_homes_before_resume(tmp_path, monkeypatch):
    import tomllib

    from codex_auto import runner
    from codex_auto.quota_events import QuotaFailure
    from codex_auto.rotation import RotationState

    monkeypatch.setenv("HOME", str(tmp_path))
    main = tmp_path / ".codex"
    target = tmp_path / ".multicodex/target"
    outside = tmp_path / ".multicodex/outside"
    workspace = tmp_path / "scripts"
    for path in (main, target, outside, workspace):
        path.mkdir(parents=True)
    (main / "config.toml").write_text(f'[projects."{tmp_path}"]\ntrust_level = "trusted"\n')
    (target / "config.toml").write_text('# preserve this comment\nmodel = "fixture"\n')
    (outside / "config.toml").write_text(f'[projects."{workspace}"]\ntrust_level = "trusted"\n')
    state = RotationState(tmp_path)
    state.set_group("test", [".codex", "target"])
    monkeypatch.setattr(runner, "RotationState", lambda: RotationState(tmp_path))

    seen = {}

    @contextmanager
    def probe(binary, env, timeout, *, quiet):
        assert quiet
        home = project_trust.Path(env["CODEX_HOME"])
        config = home / "config.toml"

        def request(_id, method, params):
            if method == "config/read":
                return {
                    "config": tomllib.loads(config.read_text()),
                    "layers": [{"name": {"type": "user", "file": str(config)}, "version": "v1"}],
                }
            assert method == "config/batchWrite"
            assert params["expectedVersion"] == "v1"
            seen[home] = [edit["keyPath"] for edit in params["edits"]]
            assert all(edit["value"] == "trusted" for edit in params["edits"])
            return {"status": "ok"}

        yield request

    monkeypatch.setattr(project_trust, "probe_session", probe)
    failure = QuotaFailure("00000000-0000-4000-8000-000000000001", tmp_path, None)

    def run(binary, args, home, **kwargs):
        return (runner.EXHAUSTED, failure) if home == main else (0, None)

    def preflight(binary, home, failure):
        assert home == target
        assert seen[target] == [
            f"projects.{json.dumps(str(tmp_path))}.trust_level",
            f"projects.{json.dumps(str(workspace))}.trust_level",
        ]
        assert set(seen) == {main, target, outside}
        return True

    monkeypatch.setattr(runner, "_run_session", run)
    monkeypatch.setattr(runner, "_resume_args", lambda *args: ["resume", failure.thread_id])
    monkeypatch.setattr(runner, "_ensure_resume", preflight)
    monkeypatch.setattr(runner, "_sync_resume_goal", lambda *args: True)
    monkeypatch.setattr(runner, "_record_exit_quota", lambda *args: None)
    monkeypatch.setattr(runner, "log_note", lambda *args: None)
    assert runner.run_rotation("/fixture", [], ".codex", "test") == 0


def test_sync_does_not_share_an_approval_over_an_explicit_denial(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    paths = [tmp_path / ".codex", tmp_path / ".multicodex/deny", tmp_path / ".multicodex/new"]
    for home in paths:
        home.mkdir(parents=True)
    for home, level in zip(paths, ("trusted", "untrusted"), strict=False):
        (home / "config.toml").write_text(f'[projects."{tmp_path}"]\ntrust_level = "{level}"\n')

    def unexpected(*args, **kwargs):
        pytest.fail("conflicting approval should not be written")

    monkeypatch.setattr(project_trust, "probe_session", unexpected)
    project_trust.sync_project_trust("/fixture")


@pytest.mark.parametrize("existing", [None, "trusted", "untrusted", "parent-denied", "peer-denied"])
def test_exact_directory_preflight(tmp_path, monkeypatch, existing):
    monkeypatch.setenv("HOME", str(tmp_path))
    repo = tmp_path / "repo"
    folder = repo / "sub"
    folder.mkdir(parents=True)
    home = tmp_path / ".codex"
    peer = tmp_path / ".multicodex" / "peer"
    home.mkdir()
    peer.mkdir(parents=True)
    config = home / "config.toml"

    def project(path, level):
        return f'[projects."{path}"]\ntrust_level = "{level}"\n'

    config.write_text(project(repo, "untrusted" if existing == "parent-denied" else "trusted"))
    if existing in ("trusted", "untrusted"):
        config.write_text(config.read_text() + project(folder, existing))
    if existing == "peer-denied":
        (peer / "config.toml").write_text(project(folder, "untrusted"))
    writes = []

    def write(binary, destination, paths, *, cwd):
        assert destination == home and cwd == folder
        writes.extend(paths)
        config.write_text(config.read_text() + project(folder, "trusted"))

    monkeypatch.setattr(project_trust, "_write_approvals", write)
    for _ in range(2):
        project_trust.ensure_cwd_trust("native", home, folder)
    assert writes == ([folder] if existing is None else [])


@pytest.mark.parametrize("mode", ["handoff", "picker", "manual", "disabled"])
def test_runner_checks_requested_directory_before_native_trust(tmp_path, monkeypatch, mode):
    from queue import SimpleQueue
    from types import SimpleNamespace
    from unittest.mock import Mock

    from codex_auto import runner

    monkeypatch.setenv("CODEX_AUTO_TRUST_CWD", "0" if mode == "disabled" else "1")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(runner, "sync_project_trust", lambda *_: None)
    monkeypatch.setattr(runner, "_prepare_manual_resume", lambda *a, **kw: None)
    monkeypatch.setattr(runner, "ensure_local_daemon", lambda *_: None)
    monkeypatch.setattr(runner, "deduplicate_installs", lambda *_: None)
    calls = []
    folder = tmp_path / "sub"
    monkeypatch.setattr(runner, "ensure_cwd_trust", lambda *args: calls.append(args[-1]))

    @contextmanager
    def server(*args, **kwargs):
        assert calls == ([folder] if mode == "handoff" else [])
        kwargs["before_trust_check"](folder)
        yield tmp_path / "fixture", SimpleNamespace(failures=SimpleQueue())

    monkeypatch.setattr(runner, "native_server", server)
    monkeypatch.setattr(runner.subprocess, "Popen", Mock(return_value=Mock(returncode=0)))
    args = ["resume"]
    if mode in ("handoff", "manual"):
        args.append("019b0000-aaaa-7aaa-8aaa-aaaaaaaaaaaa")
    if mode == "handoff":
        args = ["--cd", str(folder), *args]
    runner._run_session("native", args, tmp_path, rotate=False,
                        trust_source=tmp_path / "old" if mode == "handoff" else None)
    assert calls == [folder] * {"disabled": 0, "handoff": 2}.get(mode, 1)
