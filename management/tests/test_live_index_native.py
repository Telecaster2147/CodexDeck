"""Opt-in integration of shared indexes with a running native app-server."""

import json
import os
import sqlite3
import subprocess
import sys
import time
from contextlib import closing, contextmanager
from pathlib import Path

import pytest

NATIVE = os.environ.get("CODEXDECK_TEST_TUI")
THREAD_ID = "00000000-0000-7000-8000-000000000001"


@pytest.mark.skipif(not NATIVE, reason="set CODEXDECK_TEST_TUI to a native Codex binary")
@pytest.mark.parametrize("mode", ["picker", "state-db", "bridge", "account"])
def test_running_native_lists_shared_session_changes(tmp_path, mode):
    # A fresh interpreter also isolates module-level path constants from other tests.
    runtime = tmp_path / "run"
    runtime.mkdir(mode=0o700)
    temporary = tmp_path / "tmp"
    temporary.mkdir()
    root = Path(__file__).resolve().parents[2]
    env = {
        "HOME": str(tmp_path),
        "PATH": os.defpath,
        "LANG": "C.UTF-8",
        "XDG_RUNTIME_DIR": str(runtime),
        "TMPDIR": str(temporary),
        "CODEX_APP_SERVER_EXECUTABLE": str(Path(NATIVE).resolve()),
        "CODEX_AUTO_DIR": str(tmp_path / "auto"),
        "PYTHONPATH": os.pathsep.join(str(p) for p in (root / "src", root / "management/src")),
        **{f"XDG_{name.upper()}_HOME": str(tmp_path / name)
           for name in ("config", "data", "state", "cache")},
    }
    for protocol in ("http", "https", "all"):
        env[f"{protocol}_proxy"] = env[f"{protocol.upper()}_PROXY"] = "http://127.0.0.1:1"
    subprocess.run(
        [sys.executable, "-B", str(Path(__file__).resolve()), mode],
        env=env, cwd=tmp_path, check=True, timeout=60,
    )


def _write_session(home, workspace):
    folder = home / "sessions/2026/07/01"
    folder.mkdir(parents=True)
    path = folder / f"rollout-2026-07-01T12-00-00-{THREAD_ID}.jsonl"
    stamp = "2026-07-01T12:00:00.123Z"
    records = [
        dict(timestamp=stamp, type="session_meta", payload=dict(
            id=THREAD_ID, timestamp=stamp, cwd=str(workspace),
            originator="codex_cli_rs", cli_version="0.145.0", source="cli",
            thread_source="user", model_provider="fixture_source",
        )),
        dict(timestamp=stamp, type="event_msg", payload=dict(
            type="user_message", message="Fixture prompt", images=[],
            local_images=[], text_elements=[],
        )),
    ]
    if sys.argv[1] == "account":
        records[0]["payload"].update(
            account_scoped=True, creator_account_id="fixture-account", creator_user_id="fixture-user",
            source="vscode", originator="codex-tui",
        )
    path.write_text("".join(json.dumps(record) + "\n" for record in records))
    return path


def _wait_for_backfill(home):
    from codexdeck_management.session.store import find_state_db

    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        with closing(sqlite3.connect(find_state_db(home))) as db:
            if db.execute("SELECT * FROM backfill_state WHERE id=1").fetchone()[1] == "complete":
                return
        time.sleep(0.05)
    raise AssertionError("native backfill did not complete")


def _threads(client, *, archived=False, provider=None):
    mode = sys.argv[1]
    params = {"archived": archived, "limit": 25, "modelProviders": [],
              "currentAccountOnly": True, "sourceKinds": ["cli", "vscode"],
              "sortKey": "updated_at"}
    if mode == "state-db":
        params["useStateDbOnly"] = True
        if provider:
            params["modelProviders"] = [provider]
    return {thread["id"]: thread for thread in client._rpc("thread/list", params)["data"]}


@contextmanager
def _client(binary, home):
    from websockets.sync.client import unix_connect

    from codex_auto.local_server import native_server
    from codexdeck_management.session.rpc import AppServerClient

    if sys.argv[1] not in ("bridge", "account"):
        with AppServerClient(binary, home, timeout=10) as client:
            yield client
        return

    class Client:
        number = 0

        def _rpc(self, method, params):
            self.number += 1
            conn.send(json.dumps({"id": self.number, "method": method, "params": params}))
            while True:
                reply = json.loads(conn.recv(timeout=10))
                if reply.get("id") == self.number:
                    assert "error" not in reply, reply
                    return reply["result"]

    env = dict(os.environ, CODEX_HOME=str(home))
    with native_server(str(binary), env, rotate=False, reuse_daemon=False) as (sock, _):
        with unix_connect(sock, uri="ws://localhost", close_timeout=1) as conn:
            client = Client()
            client._rpc("initialize", {"clientInfo": {"name": "fixture", "version": "1"}})
            conn.send(json.dumps({"method": "initialized"}))
            yield client


def _run_native():
    from codex_auto.session_sync import refresh

    def prepare(home):
        if sys.argv[1] not in ("bridge", "account"):
            assert refresh(home)

    workspace = Path.home()
    source = workspace / ".codex"
    target = workspace / ".multicodex/target"
    binary = Path(os.environ["CODEX_APP_SERVER_EXECUTABLE"])
    target_provider = "fixture_source" if sys.argv[1] == "account" else "fixture_target"
    for home, provider in ((source, "fixture_source"), (target, target_provider)):
        home.mkdir(parents=True)
        (home / "config.toml").write_text(f'''model="gpt-5.4"
model_provider="{provider}"
check_for_update_on_startup=false
chatgpt_base_url="http://127.0.0.1:1/backend-api"
[model_providers.{provider}]
name="{provider}"
base_url="http://127.0.0.1:1/v1"
wire_api="responses"
''')
    for name in ("sessions", "archived_sessions"):
        (source / name).mkdir()
        (target / name).symlink_to(source / name)

    with _client(binary, target) as reader:
        _wait_for_backfill(target)
        assert _threads(reader) == {}
        rollout = _write_session(source, workspace)
        with _client(binary, source) as writer:
            _wait_for_backfill(source)
            if sys.argv[1] == "account":
                from codex_auto import sync_settings
                from codex_auto.constants import auto_directory

                original = rollout.read_bytes()
                sync_settings.set_enabled(auto_directory(), False)
                assert THREAD_ID not in _threads(reader)
                sync_settings.set_enabled(auto_directory(), True)
                row = _threads(reader)[THREAD_ID]
                assert row["preview"] == "Fixture prompt"
                assert Path(row["path"]).resolve() == rollout
                assert rollout.read_bytes() == original
                sync_settings.set_enabled(auto_directory(), False)
                assert THREAD_ID not in _threads(reader)
                sync_settings.set_enabled(auto_directory(), True)
                resumed = reader._rpc("thread/resume", {"threadId": THREAD_ID})
                assert resumed["thread"]["id"] == THREAD_ID
                assert rollout.read_bytes().startswith(original)
                return
            assert _threads(writer)[THREAD_ID]["preview"] == "Fixture prompt"
            # Inspect the target DB before the first native lookup, since the
            # picker can also discover new rollouts from the shared directory.
            from codexdeck_management.session.store import find_state_db
            with closing(sqlite3.connect(find_state_db(target))) as db:
                assert db.execute("SELECT id FROM threads").fetchall() == []
            shared_before = rollout.read_bytes()
            prepare(target)
            assert rollout.read_bytes() == shared_before
            row = _threads(reader, provider="fixture_target")[THREAD_ID]
            assert row["preview"] == "Fixture prompt"
            assert Path(row["path"]).resolve() == rollout.resolve()
            expected_provider = "fixture_target" if sys.argv[1] == "state-db" else "fixture_source"
            assert row["modelProvider"] == expected_provider
            assert _threads(writer)[THREAD_ID]["modelProvider"] == "fixture_source"

            writer._rpc("thread/name/set", {"threadId": THREAD_ID, "name": "Renamed fixture"})
            prepare(target)
            assert _threads(reader)[THREAD_ID]["name"] == "Renamed fixture"

            writer._rpc("thread/archive", {"threadId": THREAD_ID})
            prepare(target)
            assert THREAD_ID not in _threads(reader)
            archived = _threads(reader, archived=True)[THREAD_ID]
            assert archived["name"] == "Renamed fixture"
            assert Path(archived["path"]).resolve() == source / "archived_sessions" / rollout.name

            writer._rpc("thread/unarchive", {"threadId": THREAD_ID})
            prepare(target)
            assert THREAD_ID not in _threads(reader, archived=True)
            row = _threads(reader)[THREAD_ID]
            assert Path(row["path"]).resolve() == rollout.resolve()
            assert row["name"] == "Renamed fixture"


if __name__ == "__main__":
    _run_native()
