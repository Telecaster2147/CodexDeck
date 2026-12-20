"""Display model-advertised limits without inventing a live balance."""

from __future__ import annotations

import json
import math
import os
import stat
from functools import lru_cache
from pathlib import Path

_LIMIT = 16 * 1024 * 1024


@lru_cache(maxsize=32)
def _limits(path: Path, stamp: os.stat_result, model: str) -> tuple[int, float | None]:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if not os.path.samestat(stamp, os.fstat(fd)):
            return 0, None
        data = json.loads(stream.read(_LIMIT + 1))
    if not isinstance(data, dict) or not isinstance(data.get("models"), list):
        return 0, None
    matches = [m for m in data["models"] if isinstance(m, dict) and m.get("slug") == model]
    if len(matches) != 1:
        return 0, None
    duration = matches[0].get("persistent_turn_budget")
    cost = matches[0].get("persistent_cost_budget")
    seconds = duration.get("budget_seconds") if isinstance(duration, dict) else None
    amount = cost.get("initial_budget") if isinstance(cost, dict) else None
    if (not isinstance(amount, (int, float)) or isinstance(amount, bool)
            or not math.isfinite(amount) or amount <= 0):
        amount = None
    return seconds if type(seconds) is int and 0 < seconds <= 2**32 - 1 else 0, amount


def budget_label(home: Path, model: str, language: str) -> str:
    path = home / "models_cache.json"
    try:
        info = path.lstat()
        if not model or not stat.S_ISREG(info.st_mode) or info.st_size > _LIMIT:
            return ""
        seconds, amount = _limits(path, info, model)
    except (OSError, ValueError, OverflowError, RecursionError):
        return ""
    values = []
    if seconds:
        values.append(f"{seconds}s")
    if amount is not None:
        values.append(f"{amount:g} units" if language == "en" else f"{amount:g} 单位")
    if not values:
        return ""
    label = "Catalog budget" if language == "en" else "模型目录预算"
    return f"Persistent · {label} {' / '.join(values)}"
