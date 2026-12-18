"""Carry an existing directory trust decision across an automatic Home rotation."""

from __future__ import annotations

import json
import os
import subprocess
import tomllib
from pathlib import Path

from websockets.exceptions import WebSocketException

from .cli import load_settings
from .homes import home_path, list_homes
from .local_server import probe_session
from .storage import log_note


def _keys(cwd: Path) -> tuple[Path, ...]:
    paths = [cwd.resolve(strict=True), cwd]
    # A saved Git checkout decision can cover a resumed session in a subdirectory.
    try:
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        result = subprocess.run(
            ["git", "-C", str(cwd), "rev-parse", "--show-toplevel"],
            env=env,
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        if result.returncode == 0:
            root = Path(result.stdout.removesuffix("\n"))
            if root.is_absolute() and paths[0].is_relative_to(root.resolve()):
                paths.extend((root.resolve(), root))
    except (OSError, UnicodeError, subprocess.TimeoutExpired):
        pass
    return tuple(dict.fromkeys(paths))


def _projects(config: object) -> dict:
    projects = config.get("projects") if isinstance(config, dict) else None
    return projects if isinstance(projects, dict) else {}


def _decision(projects: dict, keys: tuple[Path, ...]) -> tuple[Path, str] | None:
    for key in keys:
        project = projects.get(str(key))
        if isinstance(project, dict) and project.get("trust_level") in ("trusted", "untrusted"):
            return key, project["trust_level"]
    return None


def _denied(projects: dict, cwd: Path) -> bool:
    for key, project in projects.items():
        if isinstance(project, dict) and project.get("trust_level") == "untrusted":
            path = Path(key)
            if path.is_absolute() and cwd.is_relative_to(path.resolve()):
                return True
    return False


def _has_denied_layer(response: dict) -> bool:
    return any(
        isinstance(layer, dict) and "is marked as untrusted" in str(layer.get("disabledReason", ""))
        for layer in (response.get("layers") or ())
    )


def carry_project_trust(binary: str, source: Path, destination: Path, cwd: Path) -> None:
    """Copy a verified, explicitly saved approval using Codex's versioned config write."""
    try:
        config_path = destination / "config.toml"
        if (
            source == destination
            or not cwd.is_absolute()
            or not cwd.is_dir()
            or config_path.is_symlink()
        ):
            return
        source_projects = _projects(tomllib.loads((source / "config.toml").read_text()))
        if not source_projects:
            return
        keys = _keys(cwd)
        decision = _decision(source_projects, keys)
        if decision is None or decision[1] != "trusted" or _denied(source_projects, keys[0]):
            return
        if config_path.exists():
            local_target = _projects(tomllib.loads(config_path.read_text()))
            if _decision(local_target, keys) or _denied(local_target, keys[0]):
                return

        read = {"cwd": str(cwd), "includeLayers": True}
        with probe_session(binary, {**os.environ, "CODEX_HOME": str(source)}, 5) as request:
            if request is None:
                return
            effective = request(2, "config/read", read)
            projects = _projects(effective.get("config"))
            if (
                _decision(projects, keys) != decision
                or _denied(projects, keys[0])
                or _has_denied_layer(effective)
            ):
                return

        with probe_session(binary, {**os.environ, "CODEX_HOME": str(destination)}, 5) as request:
            if request is None:
                return
            target = request(2, "config/read", read)
            config = target.get("config")
            layers = target.get("layers")
            if not isinstance(config, dict) or not isinstance(layers, list):
                return
            projects = _projects(config)
            if _decision(projects, keys) or _denied(projects, keys[0]) or _has_denied_layer(target):
                return
            for layer in layers:
                if not isinstance(layer, dict):
                    continue
                name = layer.get("name")
                version = layer.get("version")
                if (
                    isinstance(name, dict)
                    and name.get("type") == "user"
                    and name.get("file") == str(config_path)
                    and not name.get("profile")
                    and isinstance(version, str)
                    and version
                ):
                    key = json.dumps(str(decision[0]), ensure_ascii=False)
                    request(
                        3,
                        "config/value/write",
                        {
                            "keyPath": f"projects.{key}.trust_level",
                            "value": "trusted",
                            "mergeStrategy": "replace",
                            "filePath": str(config_path),
                            "expectedVersion": version,
                        },
                    )
                    return
    except (OSError, ValueError, RuntimeError, WebSocketException):
        # The native prompt is the fallback if an approval cannot be transferred.
        return


def _local_projects(home: Path) -> dict:
    config = home / "config.toml"
    if config.is_symlink():
        raise ValueError("config.toml is a symlink")
    try:
        return _projects(tomllib.loads(config.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return {}


def trust_cwd_enabled() -> bool:
    override = os.environ.get("CODEX_AUTO_TRUST_CWD")
    return (override if override is not None else load_settings().get("CODEX_AUTO_TRUST_CWD")) == "1"


def ensure_cwd_trust(binary: str, home: Path, cwd: Path) -> None:
    """Preflight only the exact directory requested by the native TUI or handoff."""
    try:
        if not cwd.is_absolute() or not cwd.is_dir():
            return
        path = cwd.resolve(strict=True)
        if path == path.parent:
            return
        local = _local_projects(home)
        if _decision(local, (path, cwd)) or _denied(local, path):
            return
        for name in list_homes():
            peer = home_path(name)
            if peer != home and _denied(_local_projects(peer), path):
                return
        _write_approvals(binary, home, [path], cwd=path)
        if _decision(_local_projects(home), (path,)) != (path, "trusted"):
            raise RuntimeError("missing exact directory after write")
        log_note(home, "已补充当前工作目录信任")
    except (OSError, ValueError, RuntimeError, WebSocketException) as exc:
        log_note(home, f"目录信任预检未完成 · {type(exc).__name__}，保留原生确认")


def _missing_approvals(approved: set[Path], projects: dict) -> list[Path]:
    denied = {
        Path(key).resolve() for key, project in projects.items()
        if isinstance(project, dict) and project.get("trust_level") == "untrusted"
        and Path(key).is_absolute()
    }
    return [
        path
        for path in sorted(approved)
        if _decision(projects, (path,)) is None
        and not any(path.is_relative_to(parent) for parent in denied)
    ]


def sync_project_trust(binary: str) -> None:
    """Share explicit approvals across managed Homes before a rotation preflight."""
    homes = {}
    for name in list_homes():
        try:
            home = home_path(name)
            homes[home] = _local_projects(home)
        except (OSError, ValueError):
            continue

    # Deduplicate repeated config keys before hitting the filesystem. Resolve
    # again on every preflight so a changed denial cannot leak across handoffs.
    trusted_keys: set[Path] = set()
    denied_keys: set[Path] = set()
    for projects in homes.values():
        for key, project in projects.items():
            if not isinstance(project, dict):
                continue
            path = Path(key)
            if not path.is_absolute():
                continue
            level = project.get("trust_level")
            if level == "untrusted":
                denied_keys.add(path)
            elif level == "trusted":
                trusted_keys.add(path)
    denied = {path.resolve() for path in denied_keys}
    approved = {path.resolve() for path in trusted_keys if path.is_dir()}
    # An explicit conflicting denial is never spread as an approval.
    approved = {
        path for path in approved if not any(path.is_relative_to(parent) for parent in denied)
    }

    ordered = sorted(approved)
    for home, local in homes.items():
        missing = [path for path in ordered if _decision(local, (path,)) is None]
        if not missing:
            continue
        try:
            _write_approvals(binary, home, missing)
        except (OSError, ValueError, RuntimeError, WebSocketException):
            log_note(home, "Home 信任同步未完成，保留原生信任确认")


def _write_approvals(binary: str, home: Path, missing: list[Path], *, cwd: Path | None = None) -> None:
    config_path = home / "config.toml"
    with probe_session(binary, {**os.environ, "CODEX_HOME": str(home)}, 5, quiet=True) as request:
        if request is None:
            raise RuntimeError("could not initialize trust sync")
        read = {"includeLayers": True}
        if cwd is not None:
            read["cwd"] = str(cwd)
        target = request(2, "config/read", read)
        if cwd is not None and _has_denied_layer(target):
            raise RuntimeError("project layer denied")
        config, layers = target.get("config"), target.get("layers")
        if not isinstance(config, dict) or not isinstance(layers, list):
            raise RuntimeError("could not read effective config")
        paths = _missing_approvals(set(missing), _projects(config))
        if not paths:
            return
        for layer in layers:
            if not isinstance(layer, dict):
                continue
            name, version = layer.get("name"), layer.get("version")
            if (
                isinstance(name, dict)
                and name.get("type") == "user"
                and name.get("file") == str(config_path)
                and not name.get("profile")
                and isinstance(version, str)
                and version
                and not config_path.is_symlink()
            ):
                reply = request(
                    3,
                    "config/batchWrite",
                    {
                        "edits": [
                            {
                                "keyPath": f"projects.{json.dumps(str(path), ensure_ascii=False)}.trust_level",
                                "value": "trusted",
                                "mergeStrategy": "replace",
                            }
                            for path in paths
                        ],
                        "filePath": str(config_path),
                        "expectedVersion": version,
                    },
                )
                if reply.get("status") != "ok":
                    raise RuntimeError("native trust sync was rejected or overridden")
                return
        raise RuntimeError("no versioned user config layer")
