"""Read-only quota rows and totals shared by the CLI and management panel."""

from __future__ import annotations

import json
import os
import time
from collections import defaultdict
from collections.abc import Collection
from dataclasses import dataclass, replace
from pathlib import Path

from .cli import parse_wrapper_args
from .constants import AUTO_DIR
from .home_wake import load_snapshots
from .homes import home_path, list_homes
from .plans import normalize_plan
from .rotation import RotationState

_MAX_RESET = 253402214400


@dataclass(frozen=True)
class QuotaTotal:
    remaining: int | None
    confirmed: int
    total: int
    not_applicable: int = 0


@dataclass(frozen=True)
class OtherQuotaWindow:
    minutes: int | None
    remaining: int | None
    reset: int | None
    previous_remaining: int | None

    @property
    def label(self) -> str:
        if self.minutes is None:
            return "?"
        if self.minutes % 1440 == 0:
            return f"{self.minutes // 1440}d"
        if self.minutes % 60 == 0:
            return f"{self.minutes // 60}h"
        return f"{self.minutes}m"


@dataclass(frozen=True)
class QuotaRow:
    name: str
    status: str
    in_scope: bool
    available: bool
    short: int | None
    week: int | None
    checked_at: int | None
    duplicate_account: bool
    short_reset: int | None
    week_reset: int | None
    previous_short: int | None
    previous_week: int | None
    stale: bool
    exists: bool
    blocked_until: int | None
    woken_at: int | None = None
    limit_reason: str | None = None
    short_applicable: bool | None = None
    week_applicable: bool | None = None
    other_windows: tuple[OtherQuotaWindow, ...] = ()
    plan_type: str | None = None


@dataclass(frozen=True)
class QuotaView:
    group: str | None
    issue: str | None
    rows: tuple[QuotaRow, ...]
    short: QuotaTotal
    week: QuotaTotal
    checked_at: int | None
    batch_scope: str | None
    batch_confirmed: int | None
    batch_total: int | None
    batch_interrupted: bool
    rotation_enabled: bool
    available_count: int


def _integer(value: object) -> int | None:
    return value if type(value) is int and 0 <= value < _MAX_RESET else None


def _window(value: object) -> tuple[int | None, int | None]:
    if not isinstance(value, dict):
        return None, None
    used, reset = _integer(value.get("used")), _integer(value.get("reset"))
    if used is None or (value.get("reset") is not None and not reset):
        return None, None
    return max(0, 100 - used), reset


def _current(remaining: int | None, reset: int | None, now: float) -> int | None:
    return remaining if reset is None or now < reset else None


def quota_row(
    state: RotationState, name: str, now: float, entry: object, *, exists: bool, in_scope: bool,
) -> QuotaRow:
    entry = entry if isinstance(entry, dict) else {}
    windows = entry.get("status")
    windows = windows if isinstance(windows, dict) else {}
    previous_short, short_reset = _window(windows.get("short"))
    previous_week, week_reset = _window(windows.get("week"))
    recorded_revision = entry.get("quota_revision")
    revision = state.quota_revision.get(name)
    matching = revision == recorded_revision
    short = _current(previous_short, short_reset, now) if matching and exists else None
    week = _current(previous_week, week_reset, now) if matching and exists else None
    others = windows.get("other")
    other_windows = []
    if isinstance(others, (list, tuple)):
        for value in others:
            previous, reset = _window(value)
            if previous is None:
                continue
            minutes = _integer(value.get("minutes")) or None
            remaining = _current(previous, reset, now) if matching and exists else None
            other_windows.append(OtherQuotaWindow(minutes, remaining, reset, previous))
    current_other_limits = tuple(window.remaining for window in other_windows)
    # A complete snapshot with at least one reported window confirms absence.
    # Older sparse caches without an explicit completeness flag stay unknown.
    complete = (
        windows.get("incomplete") is False and matching and exists
        and (previous_short is not None or previous_week is not None or other_windows)
        and all(window.minutes is not None for window in other_windows)
    )

    def applicable(key: str, previous: int | None) -> bool | None:
        if previous is not None and matching and exists:
            return True
        if complete and key in windows and windows[key] is None:
            return False
        return None
    workspace = matching and any(
        windows.get(key) is True for key in ("hard_stop", "workspace_credits_depleted")
    )
    stopped = matching and any(windows.get(key) is True for key in ("denied", "limit_reached"))
    exhausted = 0 in (short, week, *current_other_limits)
    status = state.marker_status(name, now) if exists else "目录缺失"
    if status == "可用" and (workspace or stopped or exhausted):
        status = "不可用 · 工作区受限" if workspace else "不可用 · 额度耗尽"
    limit_reason = None
    if status.startswith("不可用"):
        if workspace or state.block_reasons.get(name) == "workspace":
            limit_reason = "工作区额度受限"
        elif week == 0:
            limit_reason = "周额度已耗尽"
        elif short == 0:
            limit_reason = "5h 额度已耗尽"
        elif stopped or exhausted:
            limit_reason = "其他额度限制或服务拒绝"
    woken_at = _integer(entry.get("woken_at"))
    identity = entry.get("identity")
    return QuotaRow(
        name=name,
        status=status,
        in_scope=in_scope,
        available=status == "可用",
        short=short,
        week=week,
        checked_at=_integer(entry.get("checked_at")),
        duplicate_account=False,
        short_reset=short_reset,
        week_reset=week_reset,
        previous_short=previous_short,
        previous_week=previous_week,
        stale=bool(windows) and (
            not matching or (short is None and previous_short is not None)
            or (week is None and previous_week is not None)
            or any(window.remaining is None for window in other_windows)
        ),
        exists=exists,
        blocked_until=state.blocked.get(name),
        woken_at=woken_at if exists and identity and woken_at and woken_at <= now else None,
        limit_reason=limit_reason,
        short_applicable=applicable("short", previous_short),
        week_applicable=applicable("week", previous_week),
        other_windows=tuple(other_windows),
        plan_type=normalize_plan(windows.get("plan_type")) if exists else None,
    )


def _home_identity(name: str, managed: Collection[str]) -> tuple[int, int] | None:
    try:
        path = home_path(name) if name in managed else None
        if path is not None and path.is_dir():
            info = path.stat()
            return info.st_dev, info.st_ino
    except (OSError, ValueError):
        pass
    return None


def quota_names(group: str | None, state: RotationState, names: Collection[str]) -> list[str]:
    members = state.groups.get(group, ()) if group else ()
    return list(dict.fromkeys((*members, *names)))


def quota_batch(directory: Path) -> dict:
    try:
        batch = json.loads((directory / "quota-query.json").read_bytes())
    except (OSError, ValueError):
        return {}
    return batch if isinstance(batch, dict) else {}


def read_quota(
    *,
    state: RotationState | None = None,
    directory: Path = AUTO_DIR,
    group: str | None = None,
    confirmed: Collection[str] | None = None,
    now: float | None = None,
) -> QuotaView:
    """Reuse the authoritative marker revision and physical Home identity for totals."""
    if state is None:
        state = RotationState(directory)
    active, views = read_quota_views(state, confirmed=confirmed, now=now, only=group)
    return views[active]


def read_quota_views(
    state: RotationState, *, confirmed: Collection[str] | None = None,
    now: float | None = None, only: str | None = None, include_groups: bool = False,
    confirmed_scope: tuple[str | None, frozenset[str]] | None = None,
) -> tuple[str | None, dict[str | None, QuotaView]]:
    """Derive every requested view from a single local snapshot and identity scan."""
    directory = state.path.parent
    now = time.time() if now is None else now
    config, _, _ = parse_wrapper_args([], directory=directory)
    override = config["home_group"]
    if only is None:
        only = state.selected if override is None else override
    active = only or None
    groups = dict.fromkeys([active, None, *state.groups] if include_groups else [active])
    managed = list_homes()
    managed_set = set(managed)
    scopes = {group: set(state.groups.get(group, ())) if group else managed_set for group in groups}
    ordered_names = {group: quota_names(group, state, managed) for group in groups}
    names = dict.fromkeys(name for names in ordered_names.values() for name in names)
    batch = quota_batch(directory)
    enabled = config["account_switch"] and os.environ.get("CODEX_NO_AUTO_SWITCH") != "1"
    snapshots = load_snapshots(directory)
    accounts: dict[str, str] = {}
    home_ids = {}
    rows = []
    for name in names:
        home_ids[name] = _home_identity(name, managed_set)
        entry = snapshots.get(name)
        row = quota_row(
            state, name, now, entry, exists=home_ids[name] is not None, in_scope=True,
        )
        if row.exists and isinstance(entry, dict):
            identity = entry.get("identity")
            if isinstance(identity, str) and identity:
                accounts[name] = identity
        rows.append(row)
    account_homes = defaultdict(set)
    for name, account in accounts.items():
        account_homes[account].add(home_ids[name])
    rows = [replace(row, duplicate_account=len(account_homes[accounts[row.name]]) > 1)
            if row.name in accounts else row for row in rows]

    by_name = {row.name: row for row in rows}
    always_in_scope = set.intersection(*scopes.values())
    unscoped = {row.name: replace(row, in_scope=False) for row in rows if row.name not in always_in_scope}
    blocked_ids = {home_ids[row.name] for row in rows if row.exists and not row.available}
    views = {}
    for group, scope in scopes.items():
        issue = f"轮换组不存在：{group}" if group and group not in state.groups else None
        ordered = [
            by_name[n] if n in scope else unscoped[n]
            for n in ordered_names[group]
        ]
        relevant = confirmed_scope is None or confirmed_scope == (group, frozenset(scope))
        views[group] = _summarize(
            group, issue, ordered, scope, home_ids, blocked_ids, confirmed if relevant else None, batch, enabled,
        )
    return active, views


def _summarize(group, issue, rows, scope, home_ids, blocked_ids, confirmed, batch, enabled) -> QuotaView:
    scope_ids = {home_ids[name] or name for name in scope}
    available = set()
    short: dict[tuple[int, int], int] = {}
    week: dict[tuple[int, int], int] = {}
    short_absent, week_absent = set(), set()
    short_present, week_present = set(), set()
    for row in rows:
        identity = home_ids[row.name]
        if not row.in_scope or identity is None:
            continue
        if identity not in blocked_ids:
            available.add(identity)
        if row.short_applicable is False:
            short_absent.add(identity)
        elif row.short_applicable is True:
            short_present.add(identity)
        if row.week_applicable is False:
            week_absent.add(identity)
        elif row.week_applicable is True:
            week_present.add(identity)
        if confirmed is not None and row.name not in confirmed:
            continue
        # Weekly balance survives temporary blocks. Only usable Homes contribute 5h.
        if identity in available and row.short is not None:
            short.setdefault(identity, row.short)
        if row.week is not None:
            week.setdefault(identity, row.week)

    def total(windows: dict[tuple[int, int], int], absent: set[tuple[int, int]]) -> QuotaTotal:
        return QuotaTotal(
            sum(windows.values()) if windows else None, len(windows), len(scope_ids), len(absent),
        )

    scope_label = batch.get("scope")
    checked_at = _integer(batch.get("finished_at"))
    if checked_at is None:
        checked_at = max((row.checked_at for row in rows if row.checked_at is not None), default=None)
    return QuotaView(
        group=group,
        issue=issue,
        rows=tuple(rows),
        short=total(short, short_absent - short_present),
        week=total(week, week_absent - week_present),
        checked_at=checked_at,
        batch_scope=scope_label if isinstance(scope_label, str) else None,
        batch_confirmed=_integer(batch.get("confirmed")),
        batch_total=_integer(batch.get("total")),
        batch_interrupted=batch.get("interrupted") is True,
        rotation_enabled=enabled,
        available_count=len(available),
    )
