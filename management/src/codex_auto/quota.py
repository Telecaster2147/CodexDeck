"""Query quota in private native connections and merge confirmed replies."""

from __future__ import annotations

import argparse
import sys
import threading
import time
from collections.abc import Callable, Generator, Mapping
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from pathlib import Path
from typing import NamedTuple

from websockets.exceptions import WebSocketException

from .cli import parse_wrapper_args, resolve_real_codex
from .constants import AUTO_DIR
from .home_wake import (
    ProbeError,
    QuotaTransportError,
    WakeClient,
    _check_home,
    changed_full_window,
    load_snapshots,
    publish_status,
    quota_env,
    quota_probe_lock,
    save_snapshot,
    schedule_wake,
    wake_skip_reason,
    workspace_marker,
)
from .home_wake import wake_quota as wake_quota
from .homes import home_path, list_homes
from .local_server import probe_connection
from .quota_view import QuotaRow as QuotaRow
from .quota_view import QuotaTotal as QuotaTotal
from .quota_view import QuotaView as QuotaView
from .quota_view import quota_row
from .quota_view import read_quota as read_quota
from .rotation import QuotaVersion, RotationState
from .show import format_quota_row, quota_query_status, render_quota_totals, terminal_style
from .storage import log_note, write_auto_config

_MAX_PROBES = 3
_COMMIT = threading.Lock()


class QuotaReceipt(NamedTuple):
    row: QuotaRow
    revision: int
    wake_skip: str


class QuotaRefresh(NamedTuple):
    before: str
    after: str
    reason: str | None
    wake: bool


def _parallel_refresh(
    binary: str,
    directory: Path,
    names: list[str],
    stop: threading.Event,
    *,
    expired: Mapping[str, QuotaVersion] | None = None,
    receipts: dict[str, QuotaReceipt] | None = None,
    group: str | None = None,
) -> Generator[tuple[str, QuotaRefresh]]:
    def probe(name: str) -> QuotaRefresh | None:
        # A queued job may outlive the group that authorized its network request.
        if group is not None and name not in RotationState(directory).groups.get(group, ()):
            return None
        options = {} if expired is None else {"expected": expired[name]}
        if receipts is not None:
            options["receipts"] = receipts
        return _refresh_home(binary, directory, name, stop, **options)

    with ThreadPoolExecutor(max_workers=_MAX_PROBES, thread_name_prefix="quota") as pool:
        completed = False
        try:
            jobs = {}
            for name in dict.fromkeys(names):
                if stop.is_set():
                    break
                jobs[pool.submit(probe, name)] = name
            for job in as_completed(jobs):
                result = job.result()
                if result is not None:
                    yield jobs[job], result
            completed = True
        finally:
            # Signal running probes before executor shutdown waits for their cleanup.
            if not completed:
                stop.set()
                pool.shutdown(wait=True, cancel_futures=True)


def refresh_quota(
    binary: str,
    directory: Path,
    names: list[str],
    *,
    stop: threading.Event | None = None,
    wait: bool = False,
    receipts: dict[str, QuotaReceipt] | None = None,
    group: str | None = None,
) -> Generator[tuple[str, QuotaRefresh]]:
    """Run a query-only batch. Close the iterator when cancelling downstream."""
    stop = stop if stop is not None else threading.Event()
    with quota_probe_lock(directory, stop=stop, wait=wait) as acquired:
        if not acquired:
            raise ProbeError("查询已中断" if stop.is_set() else "已有额度查询或 Home 操作正在进行，请稍后重试")
        yield from _parallel_refresh(binary, directory, names, stop, receipts=receipts, group=group)


def _refresh_home(
    binary: str,
    directory: Path,
    name: str,
    stop: threading.Event | None = None,
    *,
    expected: QuotaVersion | None = None,
    verify_target: Callable[[], None] | None = None,
    expected_identity: str | None = None,
    receipts: dict[str, QuotaReceipt] | None = None,
) -> QuotaRefresh:
    """Called under the batch lock. Only the snapshot merge needs serialization."""
    state = RotationState(directory)
    try:
        if stop is not None and stop.is_set():
            raise ProbeError("查询已中断")
        if verify_target is not None:
            verify_target()
        home = home_path(name)
        if not home.is_dir():
            raise ProbeError("Home 目录缺失")
        previous = state.quota_version(name)
        if expected is not None and state.pending_version(name, time.time()) != expected:
            raise ProbeError("标记已被其他操作更新")
        env = quota_env(home)
        with probe_connection(binary, env, reuse_daemon=False, quiet=True) as connection:
            client = WakeClient(connection, stop=stop)
            client.initialize(home)
            try:
                identity, snapshot = client.snapshot(timeout=5 if expected is not None else 10)
            except QuotaTransportError:
                if expected is not None:
                    raise
                identity, snapshot = client.snapshot(timeout=10)
        with _COMMIT:
            if stop is not None and stop.is_set():
                raise ProbeError("查询已中断")
            if verify_target is not None:
                verify_target()
            if expected_identity is not None and expected_identity != identity:
                raise ProbeError("确认后账号身份已变化")
            saved = load_snapshots(directory)
            entry = saved.get(name)
            entry = entry if isinstance(entry, dict) else {}
            now = int(time.time())
            workspace = state.block_reasons.get(name) == "workspace" or workspace_marker(
                home, previous[1], entry, identity,
            )
            result = publish_status(
                state, name, previous, snapshot, now, workspace, refresh_only=True,
            )
            updated = {}
            if result[2] is None:
                try:
                    updated = save_snapshot(
                        directory,
                        saved,
                        name,
                        entry,
                        identity,
                        snapshot,
                        now,
                        wake_window=(
                            changed_full_window(entry, identity, snapshot, now)
                            if expected is None else None
                        ),
                        quota_revision=previous[0] + 1,
                    )
                except OSError:
                    return QuotaRefresh(result[0], result[1], "标记已保存，额度快照写入失败", False)
            wake = (
                expected is None
                and result[2] is None
                and identity is not None
                and (snapshot.outcome(now) == "ready" or "wake_window" in updated)
                and (not workspace or snapshot.workspace_clear)
            )
            if result[2] is None and receipts is not None:
                receipts[name] = QuotaReceipt(
                    quota_row(state, name, now, updated, exists=True, in_scope=False),
                    previous[0] + 1,
                    wake_skip_reason(updated),
                )
            return QuotaRefresh(*result, wake)
    except (OSError, ProbeError, ValueError, WebSocketException) as error:
        state.load()
        status = state.status(name, time.time())
        if isinstance(error, TimeoutError) or (
            isinstance(error, ProbeError) and str(error).endswith(" timed out")
        ):
            reason = "查询超时"
        elif isinstance(error, ProbeError) and str(error) == "account/rateLimits/read rejected":
            reason = "原生 Codex 未返回额度，请检查登录状态或连接"
        elif isinstance(error, ProbeError):
            reason = str(error)
        elif status == "目录缺失":
            reason = "Home 已移除"
        else:
            reason = "查询未完成"
        return QuotaRefresh(status, status, f"{reason}，沿用当前标记", False)


def refresh_and_wake_home(
    binary: str,
    directory: Path,
    name: str,
    *,
    stop: threading.Event,
    verify_target: Callable[[], None],
    expected_identity: str | None,
    report: Callable[[str, str | None], None],
) -> None:
    """Probe and, if eligible, wake one Home while holding the shared quota lock."""
    with quota_probe_lock(directory, stop=stop, wait=False) as acquired:
        if not acquired:
            raise ProbeError("查询已中断" if stop.is_set() else "已有额度查询或 Home 操作正在进行，请稍后重试")
        result = _refresh_home(
            binary, directory, name, stop, verify_target=verify_target,
            expected_identity=expected_identity,
        )
        if result.reason:
            raise ProbeError(result.reason)
        snapshots = load_snapshots(directory)
        if not result.wake:
            report("skipped", wake_skip_reason(snapshots.get(name)))
            return
        _check_home(binary, directory, RotationState(directory), name, snapshots, stop, report,
                    verify_target=verify_target)


def persist_quota_batch(
    directory: Path, scope: str, confirmed: int, total: int, *, interrupted: bool = False,
) -> None:
    try:
        write_auto_config(directory / "quota-query.json", {
            "finished_at": int(time.time()), "scope": scope,
            "confirmed": confirmed, "total": total, "interrupted": interrupted,
        })
    except OSError as error:
        log_note(directory, f"无法保存额度查询时间 · {error}")


def refresh_rotation_quota(
    binary: str, state: RotationState, members: list[str], *, group: str,
) -> set[str]:
    """Recheck the remaining exhausted group members without starting wake-up turns."""
    existing = set(list_homes())
    names = [name for name in members if name in existing and home_path(name).is_dir()]
    state.load()
    now = time.time()
    if not names or any(state.available(name, now) for name in names):
        return set()
    print("[codex-auto] 组内额度均已标记耗尽，正在复核一次。", file=sys.stderr)
    recovered = set()
    confirmed = attempted = 0
    try:
        for name, (_, after, reason, _) in refresh_quota(
            binary, state.path.parent, names, wait=True, group=group,
        ):
            attempted += 1
            if reason:
                print(f"[codex-auto] {name} 复核未确认 · {reason}", file=sys.stderr)
            else:
                confirmed += 1
                if after == "可用":
                    recovered.add(name)
    except ProbeError as error:
        print(f"[codex-auto] {error}", file=sys.stderr)
    finally:
        if attempted:
            persist_quota_batch(state.path.parent, "rotation", confirmed, attempted)
    state.load()
    return recovered


def _format_refresh(
    state: RotationState, name: str, before: str, after: str, reason: str | None,
    receipt: QuotaReceipt | None = None,
) -> str:
    now = time.time()
    if receipt is None:
        state.load()
        row = quota_row(
            state, name, now, load_snapshots(state.path.parent).get(name),
            exists=after != "目录缺失", in_scope=False,
        )
    else:
        row = receipt.row
    current = format_quota_row(row, now, confirmed=reason is None)
    if reason:
        current += f" · {reason}"
    if before == after:
        return f"      {name}  {current}"
    label = terminal_style("变更", "1;36")
    previous = terminal_style(f"[{before}]", "32" if before == "可用" else "31")
    return f"{label}  {name}  {previous} → {current}"


def run_quota(args: list[str]) -> int:
    argparse.ArgumentParser(
        prog="codex-auto quota",
        description="刷新所有 Home 的额度、显示变化并后台唤醒符合条件的 Home",
    ).parse_args(args)
    confirmed: set[str] = set()
    attempted = 0
    names: list[str] = []
    try:
        config, _, _ = parse_wrapper_args([])
        binary = resolve_real_codex(config["codex_bin"])
        state = RotationState(AUTO_DIR)
        previous = read_quota(state=state)
        names = [row.name for row in previous.rows if row.exists]
        if previous.issue:
            print(f"[codex-auto] {previous.issue}", file=sys.stderr)
        if previous.checked_at is not None:
            print(render_quota_totals(previous, label="上次合计"))
            print(quota_query_status(AUTO_DIR))
        changed = 0
        candidates = set()
        print("额度刷新", flush=True)
        rows = {}
        next_row = 0
        totals = previous
        receipts: dict[str, QuotaReceipt] = {}
        with closing(refresh_quota(binary, AUTO_DIR, names, wait=True, receipts=receipts)) as batch:
            for name, (before, after, reason, wake) in batch:
                attempted += 1
                if wake:
                    candidates.add(name)
                if reason is None:
                    confirmed.add(name)
                changed += before != after
                rows[name] = _format_refresh(state, name, before, after, reason, receipts.pop(name, None))
                while next_row < len(names) and names[next_row] in rows:
                    print(rows.pop(names[next_row]), flush=True)
                    next_row += 1
                if attempted == len(names):
                    persist_quota_batch(AUTO_DIR, "all", len(confirmed), len(names))
                    state.load()
                    totals = read_quota(state=state, group=previous.group or "", confirmed=confirmed)
        if totals.issue and totals.issue != previous.issue:
            print(f"[codex-auto] {totals.issue}", file=sys.stderr)
        print(render_quota_totals(totals))
        print(quota_query_status(AUTO_DIR))
        print(
            f"\n已确认 {len(confirmed)}/{len(names)} · 标记变更 {changed}"
            f" · 未确认 {len(names) - len(confirmed)}"
        )
        if candidates:
            try:
                schedule_wake(binary, AUTO_DIR, [name for name in names if name in candidates])
            except OSError:
                print("[codex-auto] 无法启动后台唤醒", file=sys.stderr)
                return 1
        return int(len(confirmed) != len(names))
    except KeyboardInterrupt:
        persist_quota_batch(AUTO_DIR, "all", len(confirmed), len(names), interrupted=True)
        print(
            f"\n已停止额度查询，已完成 {attempted}/{len(names)} · 已确认 {len(confirmed)}。",
            file=sys.stderr,
        )
        return 130
    except (OSError, ProbeError, ValueError) as error:
        print(f"[codex-auto] {error}", file=sys.stderr)
        return 2
