"""Native connection lifecycle and foreground turn ownership."""

from __future__ import annotations

from pathlib import Path

from test_rotation import rotation as rotation


def test_native_picker_can_disconnect_and_initialize_main_connection(tmp_path, monkeypatch):
    import json
    import sys

    from websockets.sync.client import unix_connect

    from codex_auto.local_server import native_server

    monkeypatch.setenv("HOME", str(tmp_path))
    binary = tmp_path / "fixture-codex"
    binary.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "request = json.loads(sys.stdin.readline())\n"
        "assert request['method'] == 'initialize'\n"
        "print(json.dumps({'id': request['id'], 'result': {'pid': os.getpid()}}), flush=True)\n"
        "sys.stdin.read()\n"
    )
    binary.chmod(0o700)
    pids = []
    with native_server(str(binary), {}) as (socket, _):
        for request_id in (1, 2):
            with unix_connect(socket, uri="ws://localhost") as conn:
                conn.send(json.dumps({"id": request_id, "method": "initialize"}))
                reply = json.loads(conn.recv(timeout=4))
                assert reply["id"] == request_id
                pids.append(reply["result"]["pid"])
    assert pids[0] != pids[1]


def test_existing_home_daemon_is_reused_across_launches(tmp_path, monkeypatch):
    import json
    import os
    import threading
    from hashlib import sha256
    from tempfile import TemporaryDirectory

    from websockets.sync.client import unix_connect
    from websockets.sync.server import unix_serve

    from codex_auto import local_server

    monkeypatch.setenv("HOME", str(tmp_path))
    control = tmp_path / "app-server-control"
    control.mkdir(mode=0o700)
    alias = control / "app-server-control.sock"
    digest = sha256(os.fsencode(alias)).hexdigest()
    requests = []

    def daemon(conn):
        for message in conn:
            request = json.loads(message)
            requests.append(request["method"])
            conn.send(json.dumps({"id": request["id"], "result": {"daemon": True}}))

    with TemporaryDirectory(prefix=".daemon-test-", dir=Path.cwd()) as directory:
        # Keep the real Unix socket within the Linux address limit on deep CI checkouts.
        root = Path("/proc/self/cwd") / Path(directory).name
        monkeypatch.setattr(local_server, "_daemon_socket_root", lambda: root)
        alias.symlink_to(root / "unverified")
        assert local_server._local_daemon_socket(tmp_path) is None
        alias.unlink()
        alias.symlink_to(root / digest)
        with unix_serve(daemon, root / digest) as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                for _ in range(2):
                    with local_server.native_server(
                        "/no-private-backend", {"CODEX_HOME": str(tmp_path)}
                    ) as (sock, _):
                        with unix_connect(sock, uri="ws://localhost") as conn:
                            conn.send('{"id":1,"method":"thread/resume"}')
                            assert json.loads(conn.recv(timeout=3)) == {
                                "id": 1,
                                "result": {"daemon": True},
                            }
            finally:
                server.shutdown()
                worker.join(timeout=3)
    assert requests == ["thread/resume", "thread/resume"]
