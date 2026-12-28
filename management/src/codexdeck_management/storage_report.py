"""Shared Home scope, redacted results and explicit single-database approval."""

import re
from pathlib import Path

from codex_auto.homes import DEFAULT_HOME, list_homes

from .session.disk_scan import scan
from .session.log_preview import inspect_logs
from .storage_status import REASONS as REASONS
from .storage_status import reason as reason


def managed() -> dict[str, Path]:
    # Never follow an external Home. The only selectors are managed names.
    root = Path.home()
    homes = {}
    for name in list_homes():
        home = root / name if name == DEFAULT_HOME else root / ".multicodex" / name
        if home.is_dir() and home.resolve() == home:
            homes[name] = home
    return homes


def _target(name: str) -> Path:
    try:
        return managed()[name]
    except (KeyError, OSError, ValueError, RuntimeError):
        raise RuntimeError("unsafe") from None


def preview(name: str) -> dict:
    row = inspect_logs([_target(name)])[0]
    return {**row, "home": name}


def execute(name: str, token: str) -> dict:
    from .session.log_vacuum import compact_log

    if not re.fullmatch("[0-9a-f]{64}", token or ""):
        raise RuntimeError("changed")
    return compact_log(_target(name), token)


def analyze(*, stop=None) -> dict:
    from .storage_estimate import estimates

    homes = managed()
    paths = list(homes.values())
    data = scan(paths, stop=stop)
    dedup, history = estimates(homes, data["categories"], stop)
    rows = inspect_logs(paths) if paths else []
    if stop is not None and stop.is_set():
        raise InterruptedError
    if homes != managed():
        raise RuntimeError("changed")
    for name, row in zip(homes, rows, strict=True):
        row["home"] = name
    eligible = [row for row in rows if row["status"] == "ready"]
    return dict(
        **data, logs=rows, homes=len(paths), dedup=dedup, history=history,
        eligible_logs=len(eligible),
        log_estimate=sum(row["estimated_reclaim"] for row in eligible),
    )
