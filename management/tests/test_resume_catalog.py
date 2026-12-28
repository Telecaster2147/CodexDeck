from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone

import pytest

from codex_auto.resume_catalog import cached_persistent


@pytest.fixture
def home(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    catalog = {
        "fetched_at": (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(),
        "models": [{"slug": "sample", "supported_reasoning_levels": [{"effort": "persistent"}]}],
    }
    (target / "models_cache.json").write_text(json.dumps(catalog))
    return target


def test_exact_target(home):
    assert cached_persistent(home, "sample")
    assert not cached_persistent(home, "other")
    assert not cached_persistent(home.parent, "sample")
    cache = home / "models_cache.json"
    data = json.loads(cache.read_bytes())
    data["models"] *= 2
    cache.write_text(json.dumps(data))
    assert not cached_persistent(home, "sample")


@pytest.mark.parametrize("stamp", [None, 42, "-262143-01-01T00:00:00Z", "invalid", "naive", -25, 1])
def test_invalid_or_expired(home, stamp):
    cache = home / "models_cache.json"
    data = json.loads(cache.read_bytes())
    if isinstance(stamp, int) and stamp != 42:
        stamp = (datetime.now(timezone.utc) + timedelta(hours=stamp)).isoformat()
    if stamp == "naive":
        stamp = datetime.now().isoformat()
    data["fetched_at"] = stamp
    cache.write_text(json.dumps(data))
    assert not cached_persistent(home, "sample")


@pytest.mark.parametrize("config", [
    "invalid",
    'model_provider = "other"',
    'model_catalog_json = "custom.json"',
    'profile = "work"\n[profiles.work]\nmodel_provider = "other"',
    '[model_providers.openai]',
])
def test_custom_or_invalid_config(home, config):
    (home / "config.toml").write_text(config)
    assert not cached_persistent(home, "sample")


@pytest.mark.parametrize("filename", ["config.toml", "models_cache.json", "auth.json"])
@pytest.mark.parametrize("symbolic", [True, False])
def test_shared_files(home, filename, symbolic):
    path = home / filename
    path.touch()
    source = path.rename(home.parent / filename)
    if symbolic:
        path.symlink_to(source)
    else:
        path.hardlink_to(source)
    assert not cached_persistent(home, "sample")


def test_alias(home):
    alias = home.parent / "alias"
    alias.symlink_to(home)
    assert not cached_persistent(alias, "sample")


def test_auth_metadata(home):
    auth = home / "auth.json"
    auth.touch(mode=0o000)
    assert not cached_persistent(home, "sample")
    os.utime(auth, (1, 1))
    assert cached_persistent(home, "sample")


def test_invalid_catalog(home):
    cache = home / "models_cache.json"
    cache.write_bytes(b"{")
    assert not cached_persistent(home, "sample")
    cache.unlink()
    os.mkfifo(cache)
    assert not cached_persistent(home, "sample")
