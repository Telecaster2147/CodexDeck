import os

import pytest

from codexdeck_management import clean as backend


def test_replaced_daemon_executables_and_live_client(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "daemon_connection_issue", lambda _: None)
    clean = vars(backend)
    monkeypatch.setitem(clean["targets"].__globals__, "process_home", lambda _: tmp_path)
    root = tmp_path / "packages/app-server-daemon/releases/1.0/bin"

    def proc(pid, args, name="codex", parent=1):
        exe = str(root / name)
        return clean["Process"](pid, parent, os.getuid(), pid, name,
                                exe + " (deleted)", (exe, *args))

    processes = {
        10: proc(10, ["app-server", "--managed-daemon"]),
        11: proc(11, ["app-server", "daemon", "pid-update-loop"]),
        12: proc(12, [], "codex-code-mode-host", 10),
        13: proc(13, [], "python"),
    }
    homes = (tmp_path,)
    chosen = clean["all_targets"](processes, homes)
    assert set(chosen) == {10, 11, 12}
    assert not clean["blockers"](processes, chosen, 13, homes)
    assert clean["blockers"](processes, chosen, 12, homes)
    processes[14] = proc(14, ["resume"])
    assert clean["all_targets"](processes, homes) == chosen
    assert [pid for pid, _ in clean["blockers"](processes, chosen, 13, homes)] == [14]
    assert not clean["targets"](processes, tmp_path / "other")


def test_recheck_aborts_on_reused_pid_before_signalling(tmp_path, monkeypatch):
    from dataclasses import replace

    import pytest

    item = backend.Process(
        123, 1, os.getuid(), 100, "codex",
        str(tmp_path / "packages/app-server-daemon/releases/1/bin/codex"),
        ("codex", "app-server", "--managed-daemon"),
    )
    monkeypatch.setattr(backend, "snapshot", lambda: {123: replace(item, start=200)})
    monkeypatch.setattr(backend, "all_targets", lambda *_: {123: "daemon"})
    monkeypatch.setattr(backend, "blockers", lambda *_: [])
    with pytest.raises(RuntimeError, match="身份"):
        backend.recheck(item, (tmp_path,), 99, {123: item})


def test_libc_pidfd_targets_only_the_original_process(monkeypatch):
    import signal
    import subprocess

    import pytest

    monkeypatch.delattr(os, "pidfd_open", raising=False)
    monkeypatch.delattr(signal, "pidfd_send_signal", raising=False)
    acquire, send = backend.pidfd_api()
    with subprocess.Popen(["/bin/sleep", "10"]) as child:
        try:
            fd = acquire(child.pid)
            try:
                send(fd, signal.SIGTERM)
                assert child.wait(timeout=3) == -signal.SIGTERM
                assert backend.ready(fd)
                with pytest.raises(ProcessLookupError):
                    send(fd, 0)
            finally:
                os.close(fd)
        finally:
            if child.poll() is None:
                child.terminate()



def test_exiting_daemon_rechecked_but_unapproved_clients_still_block(tmp_path, monkeypatch):
    import pytest

    first = backend.Process(40, 1, os.getuid(), 5, "codex", "/codex", ("codex", "app-server"))
    second = backend.Process(41, 1, os.getuid(), 6, "codex", "/codex", ("codex", "app-server"))
    approved = {40: first, 41: second}
    states = iter([approved, {41: second}])
    monkeypatch.setattr(backend, "snapshot", lambda: next(states))
    monkeypatch.setattr(backend, "all_targets", lambda *_: {41: "managed app-server"})
    monkeypatch.setattr(backend, "blockers", lambda snap, *_: [(40, "exiting")] if 40 in snap else [])
    backend.recheck(second, (tmp_path,), 10, approved, {40})
    monkeypatch.setattr(backend, "snapshot", lambda: approved)
    with pytest.raises(RuntimeError, match="PID 40"):
        backend.recheck(second, (tmp_path,), 10, approved, {41})


def test_cross_home_remote_and_unknown_client_block(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "daemon_connection_issue", lambda _: None)
    home = tmp_path / "target"
    other = tmp_path / "elsewhere"
    daemon = backend.Process(10, 1, os.getuid(), 10, "codex", "/fixture/codex",
                             ("codex", "app-server", "--managed-daemon"))
    self_process = backend.Process(11, 1, os.getuid(), 11, "python", "/fixture/python", ())
    processes = {10: daemon, 11: self_process}
    chosen = {10: "managed app-server"}
    monkeypatch.setattr(backend, "process_home", lambda _: other)
    for args in (("--remote", "unix://example"), ("--remote=unix://example",),
                 ("app-server", "proxy")):
        processes[12] = backend.Process(12, 1, os.getuid(), 12, "codex", "/fixture/codex",
                                        ("codex", *args))
        assert [pid for pid, _ in backend.blockers(processes, chosen, 11, (home,))] == [12]
    processes[12] = backend.Process(12, 1, os.getuid(), 12, "codex", "/fixture/codex", ("codex",))
    assert not backend.blockers(processes, chosen, 11, (home,))
    monkeypatch.setattr(backend, "process_home", lambda _: None)
    assert [pid for pid, _ in backend.blockers(processes, chosen, 11, (home,))] == [12]


def test_connected_unix_daemon_is_protected_even_with_opaque_client(tmp_path, monkeypatch):
    import socket

    # Bind a short relative name to stay within Linux sun_path's byte limit.
    monkeypatch.chdir(tmp_path)
    pid = os.getpid()
    with socket.socket(socket.AF_UNIX) as listener, socket.socket(socket.AF_UNIX) as proxy:
        listener.bind("control.sock")
        listener.listen()
        assert backend.daemon_connection_issue(pid) is None
        proxy.connect("control.sock")
        assert backend.daemon_connection_issue(pid)
        peer, _ = listener.accept()
        with peer:
            assert backend.daemon_connection_issue(pid)
        proxy.close()
        assert backend.daemon_connection_issue(pid) is None
    assert backend.daemon_connection_issue(pid, proc=tmp_path)


@pytest.mark.parametrize(("problem", "expected"), [
    ("client", "protected"), ("reused", "protected"), ("permission", "failed"),
    ("timeout", "timed_out"),
])
def test_execute_json_retains_per_pid_outcomes(problem, expected, tmp_path, monkeypatch, capsys):
    import itertools
    import json
    import signal
    from contextlib import nullcontext

    from codexdeck_management import sessions
    from codexdeck_management.session import guards as sessions_guards

    processes = {
        pid: backend.Process(pid, 1, os.getuid(), pid, "codex", "/fixture/codex", ())
        for pid in (10, 20, 30)
    }
    selected = dict.fromkeys(processes, "managed app-server")
    plan = backend.CleanupPlan((tmp_path,), processes, selected, [], {}, "signature")
    handles = {}
    sent = []
    monkeypatch.setattr(sessions, "session_changes", nullcontext)
    monkeypatch.setattr(sessions_guards, "quota_exclusion", nullcontext)
    monkeypatch.setattr(backend, "inspect_cleanup", lambda *_: plan)
    monkeypatch.setattr(backend, "cleanup_homes", lambda *_: (tmp_path,))
    monkeypatch.setattr(backend, "blockers", lambda *_: [])
    monkeypatch.setattr(backend, "snapshot", lambda: {})
    monkeypatch.setattr(backend, "all_targets", lambda *_: {})
    monkeypatch.setattr(backend, "read_process", processes.__getitem__)
    clock = itertools.count()
    monkeypatch.setattr(backend.time, "monotonic", lambda: next(clock))
    fixture = tmp_path / "pidfd-fixture"
    fixture.touch()

    def acquire(pid):
        fd = os.open(fixture, os.O_RDONLY)
        handles[fd] = pid
        return fd

    def send(fd, sig):
        pid = handles[fd]
        if problem == "permission" and pid == 20:
            raise PermissionError("fixture denies signal")
        sent.append((pid, sig))

    def recheck(item, *_):
        if item.pid == 20 and problem in {"client", "reused"}:
            issues = [(40, "new client")] if problem == "client" else []
            raise backend.CleanupProtected(problem, issues)

    monkeypatch.setattr(backend, "pidfd_api", lambda: (acquire, send))
    monkeypatch.setattr(backend, "recheck", recheck)
    monkeypatch.setattr(backend, "ready", lambda fd: (handles[fd], signal.SIGTERM) in sent
                        and handles[fd] != 20)
    assert backend.main(["--execute", "--json", "--timeout", "1"]) == 2
    response = json.loads(capsys.readouterr().out)
    assert response["outcomes"]["10"] == {"status": "exited", "signals": ["TERM"]}
    assert response["outcomes"]["20"]["status"] == expected
    assert any("TERM  10" in line for line in response["messages"])
    if problem == "timeout":
        assert response["outcomes"]["20"]["signals"] == ["TERM"]
    else:
        assert sent == [(10, signal.SIGTERM)]
        assert response["outcomes"]["30"]["status"] == "not_executed"
    if problem == "client":
        assert response["outcomes"]["40"] == {"status": "protected", "signals": []}


def test_clean_cli_help_uses_codex_clean_prog(capsys):
    with pytest.raises(SystemExit) as exc:
        backend.main(["--help"])
    assert exc.value.code == 0
    help_text = capsys.readouterr().out
    assert help_text.startswith("usage: codex-clean ")
    assert "clean.py" not in help_text
