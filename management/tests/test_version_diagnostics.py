import json
from pathlib import Path
from threading import Thread
from unittest.mock import Mock

from websockets.sync.server import unix_serve

from codex_auto import local_server, show, version_diagnostics


def _package(tmp_path, *, name, manifest, content):
    program = tmp_path / "package" / "bin" / name
    program.parent.mkdir(parents=True)
    program.write_bytes(content)
    program.chmod(0o700)
    filename = "package.json" if name.endswith(".js") else "codex-package.json"
    (program.parent.parent / filename).write_text(json.dumps(manifest))
    return program


def test_reports_running_version_and_update_cache_separately(tmp_path, monkeypatch):
    program = _package(
        tmp_path, name="codex.js", manifest={"name": "@openai/codex", "version": "0.190.0"},
        content=b"#!/bin/sh\ntouch executed\n",
    )
    home = tmp_path / "home"
    home.mkdir()
    (home / "version.json").write_text('{"latest_version": "0.191.0"}')
    # Use a relative address so pytest's temporary directory length cannot exceed sun_path.
    monkeypatch.chdir(tmp_path)
    endpoint = Path("control.sock")
    monkeypatch.setattr(local_server, "_local_daemon_socket", lambda selected_home: endpoint)
    methods = []

    def serve(connection):
        request = json.loads(connection.recv(timeout=1))
        methods.append(request["method"])
        connection.send('{"method":"notification"}')
        connection.send(json.dumps({"id": request["id"], "result": {
            "userAgent": "codex_app_server_daemon/0.189.0 (Linux) codex_cli_rs/0.189.0",
        }}))

    with unix_serve(serve, str(endpoint)) as server:
        worker = Thread(target=server.serve_forever)
        worker.start()
        try:
            rows = dict(version_diagnostics.version_rows(home, str(program)))
        finally:
            server.shutdown()
            worker.join(timeout=2)

    assert methods == ["initialize"]
    assert rows["原生 CLI 版本（安装元数据）"] == "0.190.0"
    assert rows["运行中 daemon 版本（本地握手）"] == "0.189.0"
    assert rows["更新缓存（version.json）"] == "0.191.0"
    assert "版本差异" in rows
    assert not (tmp_path / "executed").exists()


def test_unverified_alias_and_cache_do_not_prove_running_version(tmp_path, monkeypatch):
    program = _package(
        tmp_path, name="codex", manifest={"version": "0.190.0-alpha.1"}, content=b"\x7fELF",
    )
    home = tmp_path / "home"
    alias = home / "app-server-control" / "app-server-control.sock"
    alias.parent.mkdir(parents=True)
    alias.symlink_to(tmp_path / "forward.sock")
    (home / "version.json").write_text('{"latest_version": "0.189.0"}')
    probe = Mock(side_effect=AssertionError("unverified socket contacted"))
    monkeypatch.setattr(version_diagnostics, "unix_connect", probe)

    rows = dict(version_diagnostics.version_rows(home, str(program)))

    assert rows["原生 CLI 版本（安装元数据）"] == "0.190.0-alpha.1"
    assert rows["运行中 daemon 版本（本地握手）"] == "本地控制端点未验证"
    assert rows["更新缓存（version.json）"] == "0.189.0"
    assert "版本差异" not in rows
    probe.assert_not_called()


def test_show_enables_version_diagnostics_only_on_request(tmp_path, monkeypatch):
    display = Mock()
    monkeypatch.setattr(show, "show_config", display)
    monkeypatch.setattr(show, "active_home", lambda settings: tmp_path)
    monkeypatch.setattr(show, "load_settings", dict)

    assert show.run_show([]) == 0
    display.assert_called_once_with(tmp_path, versions=False)
    display.reset_mock()
    assert show.run_show(["--versions"]) == 0
    display.assert_called_once_with(tmp_path, versions=True)
