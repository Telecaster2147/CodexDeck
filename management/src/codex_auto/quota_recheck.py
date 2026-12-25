"""Silently recheck only timed quota markers that still need confirmation."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from contextlib import closing
from pathlib import Path

from .home_wake import ProbeError, quota_probe_lock
from .homes import home_path, list_homes
from .quota import _parallel_refresh, _refresh_home
from .rotation import QuotaVersion, RotationState
from .storage import log_note, write_auto_config

_COOLDOWN = 60
_FOREGROUND_TIMEOUT = 12


def pending_rechecks(state: RotationState, names: list[str]) -> dict[str, QuotaVersion]:
    existing = set(list_homes())
    now = time.time()
    return {
        name: version
        for name in names
        if name in existing and home_path(name).is_dir()
        and (version := state.pending_version(name, now)) is not None
    }


def _read_attempts(directory: Path) -> dict:
    try:
        attempts = json.loads((directory / "quota-recheck.json").read_bytes())
    except (OSError, ValueError):
        return {}
    return attempts if isinstance(attempts, dict) else {}


def _recent(attempts: dict, name: str, marker: QuotaVersion, now: int) -> bool:
    attempt = attempts.get(name)
    return (
        isinstance(attempt, dict)
        and attempt.get("marker") == list(marker)
        and type(attempt.get("started_at")) is int
        and 0 <= now - attempt["started_at"] < _COOLDOWN
    )


def _record(directory: Path, attempts: dict, eligible: dict[str, QuotaVersion]) -> None:
    now = int(time.time())
    attempts.update({
        name: {"marker": list(marker), "started_at": now} for name, marker in eligible.items()
    })
    recent = {}
    for name, attempt in attempts.items():
        if (
            isinstance(attempt, dict) and type(attempt.get("started_at")) is int
            and 0 <= now - attempt["started_at"] < _COOLDOWN
        ):
            recent[name] = attempt
    write_auto_config(directory / "quota-recheck.json", recent)


def recheck_expired(
    binary: str,
    state: RotationState,
    pending: dict[str, QuotaVersion],
    *,
    first_available: bool = False,
    group: str | None = None,
) -> set[str]:
    """Confirm unchanged pending markers, coalescing attempts across Auto processes."""
    if not pending:
        return set()
    directory = state.path.parent
    stop = threading.Event()
    recovered = set()

    def publish_result(name: str, after: str, reason: str | None) -> None:
        if reason is not None:
            label = "待核"
        elif after == "可用":
            label = "已确认可用"
            recovered.add(name)
        else:
            label = "仍受限"
        try:
            log_note(home_path(name), f"到期额度复查 · {label}")
        except ValueError:
            pass

    deadline = threading.Timer(_FOREGROUND_TIMEOUT, stop.set) if first_available else None
    if deadline is not None:
        deadline.start()
    try:
        with quota_probe_lock(directory, stop=stop, wait=first_available) as acquired:
            if not acquired:
                return recovered
            state.load()
            current = pending_rechecks(state, list(pending))
            now = int(time.time())
            attempts = _read_attempts(directory)
            eligible = {
                name: marker for name, marker in pending.items()
                if current.get(name) == marker and not _recent(attempts, name, marker, now)
            }
            if eligible and first_available:
                for name, marker in eligible.items():
                    if stop.is_set():
                        break
                    if group is not None and name not in RotationState(directory).groups.get(group, ()):
                        continue
                    _record(directory, attempts, {name: marker})
                    _, after, reason, _ = _refresh_home(binary, directory, name, stop, expected=marker)
                    publish_result(name, after, reason)
                    if recovered:
                        break
            elif eligible:
                _record(directory, attempts, eligible)
                with closing(
                    _parallel_refresh(binary, directory, list(eligible), stop, expired=eligible, group=group)
                ) as results:
                    for name, (_, after, reason, _) in results:
                        publish_result(name, after, reason)
    except (OSError, ProbeError, ValueError):
        # The original marker stays pending if this attempt cannot be confirmed.
        pass
    finally:
        if deadline is not None:
            deadline.cancel()
        state.load()
    return recovered


def schedule_expired_recheck(
    binary: str, directory: Path, pending: dict[str, QuotaVersion], *, group: str | None = None,
) -> subprocess.Popen | None:
    if not pending:
        return None
    now = int(time.time())
    attempts = _read_attempts(directory)
    fresh = {name: marker for name, marker in pending.items()
             if not _recent(attempts, name, marker, now)}
    if not fresh:
        return None
    return subprocess.Popen(
        [sys.executable, "-m", "codex_auto.quota_recheck", binary, str(directory), json.dumps(fresh),
         *([group] if group else [])],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


if __name__ == "__main__":
    configured = {name: tuple(marker) for name, marker in json.loads(sys.argv[3]).items()}
    recheck_expired(
        sys.argv[1], RotationState(Path(sys.argv[2])), configured,
        group=sys.argv[4] if len(sys.argv) > 4 else None,
    )
