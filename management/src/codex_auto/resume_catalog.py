"""Positive local evidence for a timed-out Persistent capability check."""

from __future__ import annotations

import json
import os
import stat
import tomllib
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .config_files import read
from .config_model_capabilities import _supported


def _native_provider(config: dict) -> bool:
    if "model_catalog_json" in config or "openai_base_url" in config:
        return False
    if config.get("model_provider", "openai") != "openai":
        return False
    providers = config.get("model_providers", {})
    return isinstance(providers, dict) and "openai" not in providers


def _auth_matches(home: Path, fetched: datetime) -> bool:
    # Credential storage may be external. Never open the credential file.
    try:
        info = (home / "auth.json").lstat()
    except FileNotFoundError:
        return True
    # Native timestamps may have only second precision.
    return (
        stat.S_ISREG(info.st_mode)
        and info.st_nlink == 1
        and info.st_uid == os.geteuid()
        and int(info.st_mtime) <= int(fetched.timestamp())
    )


def cached_persistent(home: Path, model: str) -> bool:
    """Check only the destination's own native cache. Resume verifies actual effort."""
    try:
        info = home.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
            return False
        config = tomllib.loads((read(home / "config.toml") or b"").decode())
        if not _native_provider(config):
            return False
        if "profile" in config:
            profiles = config.get("profiles")
            if not isinstance(profiles, dict):
                return False
            profile = profiles.get(config["profile"])
            if not isinstance(profile, dict) or not _native_provider(profile):
                return False
        raw = read(home / "models_cache.json")
        if not model or raw is None or not _supported(raw, model):
            return False
        stamp = json.loads(raw).get("fetched_at")
        if not isinstance(stamp, str) or "T" not in stamp:
            return False
        fetched = datetime.fromisoformat(stamp)
        if fetched.tzinfo is None:
            return False
        age = datetime.now(timezone.utc) - fetched
        return (
            timedelta(0) <= age <= timedelta(days=1)
            and _auth_matches(home, fetched)
            and os.path.samestat(info, home.lstat())
        )
    except (OSError, ValueError, TypeError, RecursionError, OverflowError):
        return False
