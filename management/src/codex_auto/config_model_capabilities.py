"""Validate Persistent settings against the destination Home's cached model catalog."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

from .config_files import read

MAIN_EFFORT = "model_reasoning_effort"
CHILD_EFFORT = "agents.default_subagent_reasoning_effort"
_MODEL_FIELDS = {"model", MAIN_EFFORT, "agents.default_subagent_model", CHILD_EFFORT}


def _supported(raw: bytes | None, model: object) -> bool:
    if not isinstance(model, str) or raw is None:
        return False
    catalog = json.loads(raw)
    if not isinstance(catalog, dict):
        return False
    fetched_at = catalog.get("fetched_at")
    # Native Codex marks invalidated catalogs with DateTime::<Utc>::MIN_UTC.
    if isinstance(fetched_at, str) and fetched_at.startswith("-"):
        return False
    models = catalog.get("models")
    if not isinstance(models, list):
        return False
    matches = [item for item in models if isinstance(item, dict) and item.get("slug") == model]
    if len(matches) != 1:
        return False
    efforts = matches[0].get("supported_reasoning_levels")
    return isinstance(efforts, list) and any(
        isinstance(level, dict) and level.get("effort") == "persistent" for level in efforts
    )


def validate_persistent(
    path: Path, rendered: bytes, changes: dict[str, object], before: dict[Path, bytes | None],
) -> None:
    if not _MODEL_FIELDS.intersection(changes):
        return
    config = tomllib.loads(rendered.decode("utf-8"))
    agents = config.get("agents", {})
    models = []
    if {"model", MAIN_EFFORT}.intersection(changes) and config.get(MAIN_EFFORT) == "persistent":
        models.append(config.get("model"))
    if isinstance(agents, dict) and agents.get("default_subagent_reasoning_effort") == "persistent":
        child_model = agents.get("default_subagent_model")
        if {"agents.default_subagent_model", CHILD_EFFORT}.intersection(changes) or (
            child_model is None and "model" in changes
        ):
            models.append(config.get("model") if child_model is None else child_model)
    if not models:
        return
    if config.get("model_catalog_json") or config.get("model_provider", "openai") != "openai":
        raise ValueError("Persistent 模型能力无法确认 / Persistent model capability unknown")
    cache = path.with_name("models_cache.json")
    try:
        before[cache] = read(cache)
        if all(_supported(before[cache], model) for model in models):
            return
    except (ValueError, OSError, RecursionError, OverflowError):
        pass
    raise ValueError("目标模型的 Persistent 能力未获确认 / Persistent model support unverified")


def persistent_available(home: Path, key: str) -> bool:
    """Determine whether the editor can offer the effort for this Home."""
    from .config_fields import render

    path = home / "config.toml"
    try:
        changes = {key: "persistent"}
        rendered = render(read(path) or b"", changes)
        validate_persistent(path, rendered, changes, {})
    except (ValueError, OSError, RecursionError, OverflowError):
        return False
    return True
