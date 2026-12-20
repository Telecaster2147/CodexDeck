"""Observe Codex package metadata and the active Home's local daemon."""

from __future__ import annotations

import json
import os
import re
import stat
import time
from pathlib import Path

from websockets.exceptions import WebSocketException
from websockets.sync.client import unix_connect

_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]+)?(?:\+[A-Za-z0-9.-]+)?")
_MAX_METADATA = 64 * 1024
_TIMEOUT = 2.0


def _version(value: object) -> str | None:
    return value if isinstance(value, str) and len(value) <= 80 and _VERSION.fullmatch(value) else None


def _object(data: str | bytes) -> dict:
    value = json.loads(data)
    return value if isinstance(value, dict) else {}


def _metadata(path: Path) -> dict:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            if stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                data = stream.read(_MAX_METADATA + 1)
                if len(data) <= _MAX_METADATA:
                    return _object(data)
    except (OSError, ValueError, RecursionError):
        pass
    return {}


def cli_package_version(binary: str | None) -> str | None:
    if binary is None:
        return None
    try:
        executable = Path(binary).resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    root = executable.parent.parent
    if executable.parent.name != "bin":
        return None
    if executable.name == "codex.js":
        package = _metadata(root / "package.json")
        return _version(package.get("version")) if package.get("name") == "@openai/codex" else None
    if executable.name == "codex":
        return _version(_metadata(root / "codex-package.json").get("version"))
    return None


def _probe_version(endpoint: Path) -> str | None:
    request = {"id": 1, "method": "initialize", "params": {
        "clientInfo": {"name": "codex_auto_version", "version": "1"},
    }}
    deadline = time.monotonic() + _TIMEOUT
    try:
        with unix_connect(
            str(endpoint), "ws://localhost/", proxy=None, open_timeout=_TIMEOUT,
            close_timeout=0.2, max_size=_MAX_METADATA,
        ) as connection:
            connection.send(json.dumps(request))
            while (remaining := deadline - time.monotonic()) > 0:
                message = _object(connection.recv(timeout=remaining))
                request_id = message.get("id")
                if type(request_id) is not int or request_id != request["id"]:
                    continue
                result = message.get("result")
                agent = result.get("userAgent") if isinstance(result, dict) else None
                if isinstance(agent, str):
                    fields = agent.partition("/")[2].split(maxsplit=1)
                    return _version(fields[0]) if fields else None
                return None
    except (OSError, ValueError, WebSocketException, RecursionError):
        pass
    return None


def version_rows(home: Path, binary: str | None) -> list[tuple[str, str]]:
    from .local_server import _local_daemon_socket

    cli = cli_package_version(binary)
    endpoint = _local_daemon_socket(home)
    running = _probe_version(endpoint) if endpoint is not None else None
    daemon_status = "本地控制端点未验证" if endpoint is None else "无法确认运行版本"
    rows = [
        ("原生 CLI 版本（安装元数据）", cli or "未知"),
        ("运行中 daemon 版本（本地握手）", running or daemon_status),
        ("更新缓存（version.json）", _version(_metadata(home / "version.json").get(
            "latest_version",
        )) or "无可用记录"),
    ]
    if cli is not None and running is not None and cli != running:
        rows.append(("版本差异", "原生 CLI 与运行中 daemon 版本不同"))
    return rows
