from contextlib import contextmanager
from queue import SimpleQueue
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

from codex_auto import runner


def test_native_server_opens_during_install_scan(tmp_path, monkeypatch):
    started, launched, complete = Event(), Event(), Event()

    def scan(home):
        assert home == tmp_path
        started.set()
        if launched.wait(3):
            complete.set()

    @contextmanager
    def server(*args, **kwargs):
        assert started.wait(3)
        assert not complete.is_set()
        launched.set()
        yield None, SimpleNamespace(failures=SimpleQueue())

    monkeypatch.setattr(runner, "trust_cwd_enabled", lambda: False)
    monkeypatch.setattr(runner, "ensure_local_daemon", Mock())
    monkeypatch.setattr(runner, "deduplicate_installs", scan)
    monkeypatch.setattr(runner, "native_server", server)
    frontend = Mock(returncode=0)
    frontend.poll.return_value = 0
    monkeypatch.setattr(runner.subprocess, "Popen", Mock(return_value=frontend))

    assert runner._run_session("fixture", [], tmp_path) == (0, None)
    assert complete.is_set()
