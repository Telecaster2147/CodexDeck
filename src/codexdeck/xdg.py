"""Per-user XDG paths shared by the monitor and the optional management package."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path


def absolute_env(name: str, environment: Mapping[str, str] | None = None) -> Path | None:
    values = os.environ if environment is None else environment
    value = Path(values.get(name) or "")
    return value if value.is_absolute() else None


def config_home(environment: Mapping[str, str] | None = None) -> Path:
    return absolute_env("XDG_CONFIG_HOME", environment) or Path.home() / ".config"


def state_home() -> Path:
    return absolute_env("XDG_STATE_HOME") or Path.home() / ".local/state"


def cache_home() -> Path:
    return absolute_env("XDG_CACHE_HOME") or Path.home() / ".cache"


def private_directory(path: Path) -> Path:
    """Create missing directories privately, leaving existing permissions alone."""
    try:
        path.mkdir(mode=0o700, exist_ok=True)
    except FileNotFoundError:
        private_directory(path.parent)
        path.mkdir(mode=0o700, exist_ok=True)
    return path
