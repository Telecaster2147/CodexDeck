import threading
import time
from pathlib import Path

from websockets.sync.client import unix_connect
from websockets.sync.server import unix_serve

from codex_auto import local_server


def test_closing_stalled_window_preserves_another_window_and_daemon(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    endpoint = Path("shared.sock")
    monkeypatch.setattr(local_server, "_local_daemon_socket", lambda home: endpoint)
    entered, release = threading.Event(), threading.Event()

    def stall_resume(thread_id):
        entered.set()
        release.wait(timeout=7)

    def echo(connection):
        for message in connection:
            connection.send(message)

    env = {"CODEX_HOME": str(tmp_path)}
    with unix_serve(echo, endpoint) as shared:
        server = threading.Thread(target=shared.serve_forever, daemon=True)
        server.start()
        with local_server.native_server("/unused", env) as (other, _):
            with unix_connect(other) as other_client:
                try:
                    started = time.monotonic()
                    with local_server.native_server(
                        "/unused", env, before_resume=stall_resume
                    ) as (stalled, _):
                        with unix_connect(stalled) as stalled_client:
                            stalled_client.send(
                                '{"id":1,"method":"thread/resume","params":{"threadId":"test"}}'
                            )
                            assert entered.wait(timeout=2)
                    assert time.monotonic() - started < 5
                finally:
                    release.set()
                other_client.send("still-connected")
                assert other_client.recv(timeout=2) == "still-connected"
        shared.shutdown()
        server.join(timeout=1)
