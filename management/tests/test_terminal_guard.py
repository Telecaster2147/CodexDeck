import fcntl
import os
import pty
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest


def wait_for(check, timeout=4):
    deadline = time.monotonic() + timeout
    while not check():
        if time.monotonic() >= deadline:
            raise AssertionError("process did not reach expected state")
        time.sleep(0.02)


def state(pid):
    return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]


@pytest.mark.parametrize("mode", ["normal", "stopped", "frontend-first", "tty-first"])
def test_lost_terminal_releases_private_writer(tmp_path, mode):
    suspend = mode != "normal"
    native = tmp_path / "native"
    native.write_text(f"#!{sys.executable}\n" + """
import fcntl, os, sys, time
from pathlib import Path
if sys.argv[1] == "app-server":
    lock = open("writer", "a")
    fcntl.flock(lock, fcntl.LOCK_EX)
    Path("backend").write_text(str(os.getpid()))
    sys.stdin.buffer.read()
else:
    from websockets.sync.client import unix_connect
    client = unix_connect(sys.argv[2].removeprefix("unix://"))
    Path("frontend").write_text(str(os.getpid()))
    try:
        os.read(0, 1)
    except OSError:
        pass
    if os.environ["ORDER"] == "tty-first":
        Path("hungup").touch()
        while not Path("release").exists():
            time.sleep(0.01)
    os._exit(0)
""")
    native.chmod(0o700)
    script = """
from pathlib import Path
from codex_auto.runner import _run_session
_run_session(str(Path.cwd() / "native"), [], Path.cwd())
"""
    env = dict(os.environ, ORDER=mode, HOME=str(tmp_path), PYTHONPATH=os.pathsep.join(sys.path),
               CODEX_AUTO_PERSIST_DAEMON="0", XDG_RUNTIME_DIR=str(tmp_path))
    master, slave = pty.openpty()
    wrapper = subprocess.Popen([sys.executable, "-c", script], cwd=tmp_path,
                               stdin=slave, stdout=slave, stderr=slave, env=env)
    os.close(slave)
    try:
        wait_for(lambda: all((tmp_path / key).exists() for key in ("backend", "frontend")))
        front = int((tmp_path / "frontend").read_text())
        backend = int((tmp_path / "backend").read_text())
        with (tmp_path / "writer").open() as lock:
            with pytest.raises(BlockingIOError):
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if suspend:
                wrapper.send_signal(signal.SIGSTOP)
                wait_for(lambda: state(wrapper.pid) == "T")
                time.sleep(0.2)
                assert state(wrapper.pid) == "T"
            if mode == "frontend-first":
                os.write(master, b"x\n")
                wait_for(lambda: state(front) == "Z")
                time.sleep(0.2)
                assert state(wrapper.pid) == "T"
            os.close(master)
            master = None
            if mode == "tty-first":
                wait_for((tmp_path / "hungup").exists)
                time.sleep(0.2)
                assert state(wrapper.pid) == "T"
                (tmp_path / "release").touch()
            wrapper.wait(timeout=4)
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            assert not Path(f"/proc/{backend}").exists()
    finally:
        (tmp_path / "release").touch()
        if master is not None:
            os.close(master)
        if wrapper.poll() is None:
            wrapper.send_signal(signal.SIGCONT)
            wrapper.wait(timeout=6)
