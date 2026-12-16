import os
import subprocess
import sys
from pathlib import Path


def test_detached_inherited_writer_cannot_hold_server_shutdown(tmp_path):
    child = (
        "import sys, time; "
        "print('{\"ready\": true}', flush=True); "
        "print('detached stderr', file=sys.stderr, flush=True); "
        "time.sleep(6)"
    )
    native = tmp_path / "native"
    native.write_text(
        f"#!{sys.executable}\n"
        "import subprocess, sys\n"
        "sys.stdin.readline()\n"
        f"subprocess.Popen([sys.executable, '-c', {child!r}], start_new_session=True)\n"
    )
    native.chmod(0o700)
    env = dict(os.environ, HOME=str(tmp_path), PYTHONPATH=os.pathsep.join(sys.path))
    script = """
import json, sys
from websockets.sync.client import unix_connect
from codex_auto.local_server import native_server
with native_server(sys.argv[1], {}, reuse_daemon=False) as (socket, _):
    with unix_connect(socket, uri="ws://localhost") as client:
        client.send('{"id":1,"method":"initialize"}')
        assert json.loads(client.recv(timeout=2)) == {"ready": True}
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(native)], cwd=Path.cwd(),
        env=env, capture_output=True, text=True, timeout=4, check=False,
    )
    assert result.returncode == 0, result.stderr
