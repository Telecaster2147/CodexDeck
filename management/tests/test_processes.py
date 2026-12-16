import os
import signal
import subprocess
import sys
import time

from codex_auto import processes


def test_pid_reuse_is_not_signalled(monkeypatch):
    sent = []
    monkeypatch.setattr(processes, "_process_identity", lambda pid: (pid, 2))
    monkeypatch.setattr(os, "kill", lambda pid, sig: sent.append((pid, sig)))
    processes._signal_identity((123, 1), signal.SIGKILL)
    assert not sent


def test_kills_child_after_parent_exits():
    script = """import subprocess, sys, time
p = subprocess.Popen([sys.executable, "-c", "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print('ready', flush=True); time.sleep(60)"], stdout=subprocess.PIPE, text=True)
p.stdout.readline()
print(p.pid, flush=True)
time.sleep(60)
"""
    parent = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True)
    child = int(parent.stdout.readline())
    identity = processes._process_identity(child)
    try:
        processes.terminate_process_tree(parent, 0.2)
        deadline = time.monotonic() + 2
        while processes._process_identity(child) == identity and time.monotonic() < deadline:
            time.sleep(0.02)
        assert parent.poll() is not None
        assert processes._process_identity(child) != identity
    finally:
        if identity:
            processes._signal_identity(identity, signal.SIGKILL)
        if parent.poll() is None:
            parent.kill()
            parent.wait()
