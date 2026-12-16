import os
import socket

from codexdeck_management import clean


def test_relative_process_home_uses_its_cwd_and_rechecks_identity(tmp_path, monkeypatch):
    pid = 40
    directory = tmp_path / str(pid)
    directory.mkdir()
    work = tmp_path / "working"
    work.mkdir()
    (directory / "environ").write_bytes(b"CODEX_HOME=../selected\0")
    (directory / "cwd").symlink_to(work)
    process = clean.Process(pid, 1, os.getuid(), 7, "codex", "/fixture/codex", ())
    monkeypatch.setattr(clean, "read_process", lambda *_: process)
    assert clean.process_home(process, tmp_path) == tmp_path / "selected"
    (directory / "cwd").unlink()
    (directory / "cwd").symlink_to("/elsewhere (deleted)")
    assert clean.process_home(process, tmp_path) is None


def test_background_diagnostics_keep_unrecognized_pids_out_of_signal_allowlist(tmp_path, monkeypatch):
    monkeypatch.setattr(clean, "process_home", lambda _: tmp_path)
    current = clean.Process(10, 1, os.getuid(), 10, "python", "/fixture/python", ())
    service = clean.Process(20, 1, os.getuid(), 20, "codex", "/nonstandard/codex",
                            ("codex", "app-server", "--managed-daemon"))
    helper = clean.Process(21, 1, os.getuid(), 21, "codex-code-mode", "/nonstandard/helper", ())
    processes = {item.pid: item for item in (current, service, helper)}
    assert clean.targets(processes, tmp_path) == {}
    issues = dict(clean.blockers(processes, {}, 10, (tmp_path,)))
    assert "后台服务" in issues[20]
    assert "助手进程" in issues[21]


def test_private_auto_bridge_isolated_only_with_other_home_and_confirmed_owner(tmp_path, monkeypatch):
    from codexdeck_management import clean_connections

    process = clean.Process(20, 10, os.getuid(), 20, "codex", "/fixture/codex", ())
    runtime = tmp_path / ".ca-fixture"
    runtime.mkdir(mode=0o700)
    (runtime / ".codex-auto-runtime-v1").touch(mode=0o600)
    endpoint = runtime / "tui.sock"
    monkeypatch.chdir(runtime)
    proc = tmp_path / "proc"
    for path in (proc / "10/fd", proc / "20"):
        path.mkdir(parents=True)
    (proc / "20/environ").write_bytes(b"CODEXDECK_PRIVATE_BRIDGE=" + os.fsencode(endpoint) + b"\0")
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind("tui.sock")
        remote = f"unix://{endpoint}"
        item = clean.Process(process.pid, process.ppid, process.uid, process.start, process.comm,
                             process.exe, ("codex", "--remote", remote))
        monkeypatch.setattr(clean, "private_auto_socket",
                            lambda pid, ppid, uri: clean_connections.private_auto_socket(
                                pid, ppid, uri, proc))
        other, target = tmp_path / "other", tmp_path / "target"
        monkeypatch.setattr(clean, "process_home", lambda _: other)
        assert not clean.isolated_client(item, (target,), set())
        (proc / "10/fd/3").symlink_to(runtime)
        assert clean.isolated_client(item, (target,), set())
        assert not clean.isolated_client(item, (other,), set())
        assert not clean.isolated_client(item, (target,), {10})
