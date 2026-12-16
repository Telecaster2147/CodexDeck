from pathlib import Path

import pytest


def test_daemon_stale_socket_falls_back_once_without_switching_on_reconnect(tmp_path, monkeypatch):
    import errno
    import socket
    from unittest.mock import Mock

    from codex_auto import local_server

    monkeypatch.chdir(tmp_path)
    endpoint = Path("daemon.sock")
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(endpoint))
    monkeypatch.setattr(local_server, "_local_daemon_socket", lambda home: endpoint)
    monkeypatch.setattr(local_server, "log_note", Mock())
    monkeypatch.setattr(local_server.time, "sleep", Mock())
    bridge = local_server.LocalServer("/native", {"CODEX_HOME": str(tmp_path)})
    private = Mock(side_effect=OSError("private backend attempted"))
    monkeypatch.setattr(local_server.subprocess, "Popen", private)
    with pytest.raises(OSError, match="private backend attempted"), bridge.backend():
        pytest.fail("private launch is mocked")
    assert bridge.daemon_socket is None
    assert private.call_count == 1

    bridge.daemon_socket = endpoint
    bridge.daemon_connected = True
    with pytest.raises(OSError) as error, bridge.backend():
        pytest.fail("an attached window cannot switch backends")
    assert error.value.errno == errno.ECONNREFUSED
    assert private.call_count == 1


@pytest.mark.parametrize("error", [PermissionError, TimeoutError])
def test_daemon_uncertain_failure_keeps_daemon_selected(tmp_path, monkeypatch, error):
    from unittest.mock import MagicMock

    from codex_auto import local_server

    endpoint = tmp_path / "daemon.sock"
    transport = MagicMock()
    transport.__enter__.return_value = transport
    transport.connect.side_effect = error("cannot verify daemon")
    monkeypatch.setattr(local_server.socket, "socket", lambda *_: transport)
    monkeypatch.setattr(local_server, "_local_daemon_socket", lambda home: endpoint)
    bridge = local_server.LocalServer("/native", {"CODEX_HOME": str(tmp_path)})
    with pytest.raises(error), bridge.connect_daemon():
        pytest.fail("ambiguous error cannot fall back")
    assert bridge.daemon_socket == endpoint
    assert transport.connect.call_count == 1
