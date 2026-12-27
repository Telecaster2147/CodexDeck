"""Quota snapshots and the manual refresh command's silent wake worker."""

from __future__ import annotations

import fcntl
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path
from typing import Callable

from websockets.exceptions import WebSocketException
from websockets.sync.client import ClientConnection

from .homes import home_path, list_homes
from .local_server import probe_connection
from .plans import normalize_plan
from .processes import codex_home_in_use
from .quota_events import _workspace_hard_stop, read_exit_quota
from .rotation import ROTATION_OVERRIDES, RotationState
from .runtime import temporary_runtime
from .storage import log_note, write_auto_config

_RECENT_SECONDS = 60
_RESET_CHANGE_SECONDS = 60
_CLOCK_SLOP = 10
_SHORT_SECONDS = 5 * 3600
_WEEK_MINUTES = 7 * 24 * 60
WakeProgress = Callable[[str, str, str | None], None]


class ProbeError(RuntimeError):
    pass


class QuotaTransportError(ProbeError):
    pass


@dataclass(frozen=True)
class Window:
    used: int
    reset: int | None
    minutes: int | None = None


@dataclass(frozen=True)
class Snapshot:
    short: Window | None
    week: Window | None
    hard_stop: bool
    limit_reached: bool
    workspace_clear: bool
    other: tuple[Window, ...] = ()
    incomplete: bool = False
    denied: bool = False
    workspace_credits_depleted: bool = False
    spend_reset: int | None = None
    plan_type: str | None = None

    def windows(self) -> list[Window]:
        return [window for window in (self.short, self.week, *self.other) if window is not None]

    def outcome(self, now: int, *, refresh_only: bool = False) -> str:
        if self.hard_stop or self.denied:
            return "blocked"
        windows = self.windows()
        if any(
            window.used >= 100 and (window.reset is None or window.reset > now)
            for window in windows
        ):
            return "blocked"
        if not windows or self.incomplete or self.limit_reached:
            return "unknown"
        if any(window.used and (window.reset is None or window.reset <= now) for window in windows):
            return "unknown"
        if refresh_only or self.short is None or self.week is None:
            return "available"
        if self.short.reset is not None and self.short.reset > now:
            return "running"
        return "ready"

    def blocking_reset(self, now: int) -> int | None:
        resets: list[int] = []
        for window in self.windows():
            if window.used >= 100:
                if window.reset is None:
                    return None
                if window.reset > now:
                    resets.append(window.reset)
        if self.workspace_credits_depleted and self.short and self.short.reset is not None:
            if self.short.reset > now:
                resets.append(self.short.reset)
        elif self.hard_stop:
            if self.spend_reset is None or self.spend_reset <= now:
                return None
            resets.append(self.spend_reset)
        return max(resets, default=None)


def parse_snapshot(result: dict) -> Snapshot:
    buckets = result.get("rateLimitsByLimitId")
    status = buckets.get("codex") if isinstance(buckets, dict) else None
    if not isinstance(status, dict):
        status = result.get("rateLimits")
    if not isinstance(status, dict) or status.get("limitId") not in (None, "codex"):
        raise ProbeError("missing Codex rate-limit snapshot")
    windows = {}
    unknown_windows = []
    incomplete = False
    for key in ("primary", "secondary"):
        window = status.get(key)
        if key in status and window is None:
            continue
        if not isinstance(window, dict) or "resetsAt" not in window:
            incomplete = True
            continue
        minutes, used, reset = (
            window.get(field) for field in ("windowDurationMins", "usedPercent", "resetsAt")
        )
        if (
            type(used) is not int or used < 0
            or (reset is not None and (type(reset) is not int or not 0 < reset < 253402214400))
        ):
            incomplete = True
            continue
        if "windowDurationMins" in window and minutes is None:
            unknown_windows.append(Window(used, reset))
        elif type(minutes) is int and minutes > 0 and minutes not in windows:
            windows[minutes] = Window(
                used, reset, minutes if minutes not in (300, _WEEK_MINUTES) else None,
            )
        else:
            incomplete = True
    credits = status.get("credits")
    credits_available = isinstance(credits, dict) and (
        credits.get("hasCredits") is True or credits.get("unlimited") is True
    )
    stop_reason = status.get("rateLimitReachedType")
    spend_limit = status.get("individualLimit")
    spend_reset = None
    if isinstance(spend_limit, dict):
        remaining, reset = spend_limit.get("remainingPercent"), spend_limit.get("resetsAt")
        if (
            type(remaining) is int
            and remaining <= 0
            and type(reset) is int
            and 0 < reset < 253402214400
        ):
            spend_reset = reset
    return Snapshot(
        windows.get(300),
        windows.get(_WEEK_MINUTES),
        _workspace_hard_stop(status),
        stop_reason is not None or result.get("ordinaryUsageAllowed") is False,
        result.get("ordinaryUsageAllowed") is True
        or (status.get("spendControlReached") is False and credits_available),
        tuple(window for minutes, window in windows.items() if minutes not in (300, _WEEK_MINUTES))
        + tuple(unknown_windows),
        incomplete,
        result.get("ordinaryUsageAllowed") is False,
        workspace_credits_depleted=stop_reason
        in (
            "workspace_owner_credits_depleted",
            "workspace_member_credits_depleted",
        ),
        spend_reset=spend_reset,
        plan_type=normalize_plan(status.get("planType")),
    )


class WakeClient:
    def __init__(self, connection: ClientConnection, *, stop: threading.Event | None = None):
        self.stop = stop
        self.connection = connection
        self.request_id = 0

    def request(
        self,
        method: str,
        params: dict,
        on_message: Callable[[dict], None] | None = None,
        *,
        timeout: float = 5,
        on_sent: Callable[[], None] | None = None,
    ) -> dict:
        if self.stop is not None and self.stop.is_set():
            raise ProbeError("查询已中断")
        self.request_id += 1
        request_id = self.request_id
        self.connection.send(json.dumps({"id": request_id, "method": method, "params": params}))
        if on_sent is not None:
            on_sent()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            wait = max(0, deadline - time.monotonic())
            if self.stop is not None:
                if self.stop.is_set():
                    raise ProbeError("查询已中断")
                wait = min(wait, 0.2)
            try:
                message = json.loads(self.connection.recv(timeout=wait))
            except TimeoutError:
                if self.stop is not None and time.monotonic() < deadline:
                    continue
                raise ProbeError(f"{method} timed out") from None
            if not isinstance(message, dict):
                continue
            if message.get("id") == request_id and "method" not in message:
                result = message.get("result")
                if isinstance(result, dict):
                    return result
                if method == "account/rateLimits/read":
                    error = message.get("error")
                    detail = (
                        str(error.get("message", "")).lower() if isinstance(error, dict) else ""
                    )
                    status = re.search(r"\b(401|403|408|429|5\d\d)\b", detail.split("body=", 1)[0])
                    if status and status[1] in {"401", "403"}:
                        raise ProbeError(f"额度请求被拒绝（HTTP {status[1]}）")
                    if status and status[1] == "429":
                        raise ProbeError("额度服务查询频率受限（HTTP 429）")
                    if status:
                        raise QuotaTransportError(f"额度服务暂不可用（HTTP {status[1]}）")
                    if "authentication required" in detail:
                        raise ProbeError("该 Home 未使用 ChatGPT 登录")
                    if any(
                        word in detail
                        for word in (
                            "error sending request",
                            "timed out",
                            "connection",
                            "dns",
                            "tls",
                        )
                    ):
                        raise QuotaTransportError("原生 Codex 无法连接额度服务")
                raise ProbeError(f"{method} rejected")
            if on_message is not None:
                on_message(message)
        raise TimeoutError(method)

    def initialize(self, home: Path) -> None:
        result = self.request(
            "initialize",
            {
                "clientInfo": {"name": "codex-auto", "version": "1"},
                "capabilities": {"experimentalApi": True},
            },
        )
        if result.get("codexHome") != str(home):
            raise ProbeError("Codex Home does not match")
        self.connection.send('{"method":"initialized"}')

    def snapshot(self, *, timeout: float = 5) -> tuple[str | None, Snapshot]:
        result = self.request(
            "account/rateLimits/read",
            {"excludeResetCreditDetails": True},
            timeout=timeout,
        )
        account_id = result.get("accountId")
        identity = (
            sha256(account_id.encode()).hexdigest()
            if isinstance(account_id, str) and account_id
            else None
        )
        return identity, parse_snapshot(result)

    def wake(self, thread_id: str, *, on_sent: Callable[[], None] | None = None) -> None:
        completed = None

        def observe(message: dict) -> None:
            nonlocal completed
            params = message.get("params")
            if (
                message.get("method") == "turn/completed"
                and isinstance(params, dict)
                and params.get("threadId") == thread_id
                and isinstance(params.get("turn"), dict)
            ):
                completed = params["turn"]

        result = self.request(
            "turn/start",
            {
                "threadId": thread_id,
                "input": [{"type": "text", "text": "hi"}],
            },
            on_message=observe,
            on_sent=on_sent,
        )
        turn = result.get("turn")
        turn_id = turn.get("id") if isinstance(turn, dict) else None
        if not isinstance(turn_id, str):
            raise ProbeError("missing wake turn id")
        deadline = time.monotonic() + 20
        while completed is None and time.monotonic() < deadline:
            observe(json.loads(self.connection.recv(timeout=max(0, deadline - time.monotonic()))))
        if completed is None or completed.get("id") != turn_id:
            raise ProbeError("wake turn outcome unavailable")


def workspace_marker(home: Path, blocked: bool, entry: dict, identity: str | None) -> bool:
    if not blocked:
        return False
    marker = read_exit_quota(home, 0)
    previous = entry.get("status")
    return (marker is not None and marker.workspace) or (
        identity is not None
        and entry.get("identity") == identity
        and isinstance(previous, dict)
        and previous.get("hard_stop") is True
    )


def publish_status(
    state: RotationState,
    name: str,
    previous: tuple[int, bool, int | None],
    snapshot: Snapshot,
    now: int,
    workspace: bool,
    *,
    refresh_only: bool = False,
) -> tuple[str, str, str | None]:
    outcome = snapshot.outcome(now, refresh_only=refresh_only)
    with state.edit():
        before = state.status(name, now)
        if state.quota_version(name) != previous or name not in list_homes():
            return before, before, "标记已被其他操作更新"
        if outcome == "unknown" or (
            outcome != "blocked" and workspace and not snapshot.workspace_clear
        ):
            return before, before, "额度状态未确认，沿用原标记"
        until = snapshot.blocking_reset(now)
        # A new stop can confirm exhaustion without supplying a new retry time.
        old_until = previous[2]
        if outcome == "blocked" and until is None and old_until is not None and old_until > now:
            until = old_until
        state.set_quota_marker(
            name,
            blocked=outcome == "blocked",
            until=until,
            reason="workspace" if snapshot.hard_stop or workspace else "quota",
        )
        return before, state.status(name, now), None


def changed_full_window(
    entry: dict, identity: str | None, snapshot: Snapshot, now: int
) -> int | None:
    if identity is None or entry.get("identity") != identity or snapshot.outcome(now) != "running":
        return None
    status = entry.get("status")
    short = status.get("short") if isinstance(status, dict) else None
    previous = short.get("reset") if isinstance(short, dict) else None
    current = snapshot.short
    if (
        current is not None
        and current.used == 0
        and current.reset is not None
        and type(previous) is int
        and 0 < previous <= current.reset - _RESET_CHANGE_SECONDS
        and not _same_full_window(snapshot, entry.get("woken_window"), now)
    ):
        return current.reset
    return None


def _same_full_window(snapshot: Snapshot, reset: object, now: int) -> bool:
    short = snapshot.short
    return (
        type(reset) is int
        and snapshot.outcome(now) == "running"
        and short is not None
        and short.used == 0
        and short.reset is not None
        and abs(short.reset - reset) < _RESET_CHANGE_SECONDS
    )


def _queued_window(snapshot: Snapshot, entry: dict, now: int) -> int | None:
    """Accept a fixed reset or a still-full rolling forecast delayed by our queue."""
    reset = entry.get("wake_window")
    observed = entry.get("wake_observed_at", entry.get("checked_at"))
    short = snapshot.short
    if (
        type(reset) is not int or type(observed) is not int or not observed <= now < reset
        or not short or short.used != 0 or short.reset is None or snapshot.outcome(now) != "running"
        or _same_full_window(snapshot, entry.get("woken_window"), now)
        or entry.get("woken_window") == reset
    ):
        return None
    if _same_full_window(snapshot, reset, now):
        return short.reset
    # A dormant account can report "now + 5h" on every probe. Do not extend
    # this tolerance to initial candidate detection or confirmed wake deduplication.
    elapsed = now - observed
    if (
        short.reset > reset
        and abs(reset - observed - _SHORT_SECONDS) <= _CLOCK_SLOP
        and abs(short.reset - now - _SHORT_SECONDS) <= _CLOCK_SLOP
        and abs(short.reset - reset - elapsed) <= _CLOCK_SLOP
    ):
        return short.reset
    return None


def save_snapshot(
    directory: Path,
    saved: dict,
    name: str,
    entry: dict,
    identity: str | None,
    snapshot: Snapshot,
    now: int,
    *,
    wake_window: int | None = None,
    quota_revision: int | None = None,
) -> dict:
    same_account = identity is not None and entry.get("identity") == identity
    pending = entry.get("pending") if same_account else None
    outcome = snapshot.outcome(now)
    updated = {
        "checked_at": now,
        "quota_revision": quota_revision,
        "identity": identity,
        "status": asdict(snapshot),
        "outcome": outcome,
        "running_until": snapshot.short.reset if outcome == "running" and snapshot.short else None,
        "pending": pending,
    }
    if wake_window is not None:
        updated["wake_window"] = wake_window
        updated["wake_observed_at"] = now
    elif same_account and _same_full_window(snapshot, entry.get("wake_window"), now):
        # Preserve the observation that produced the original forecast. A
        # later quota-only read advances checked_at but not that forecast.
        updated["wake_window"] = entry["wake_window"]
        updated["wake_observed_at"] = entry.get("wake_observed_at", entry.get("checked_at"))
    if same_account and type(entry.get("woken_window")) is int:
        updated["woken_window"] = entry["woken_window"]
    if same_account and type(entry.get("woken_at")) is int:
        updated["woken_at"] = entry["woken_at"]
    saved[name] = updated
    write_auto_config(directory / "home-wake.json", saved)
    return updated


def load_snapshots(directory: Path) -> dict:
    try:
        saved = json.loads((directory / "home-wake.json").read_bytes())
    except FileNotFoundError:
        return {}
    if not isinstance(saved, dict):
        raise ValueError("额度快照文件无效")
    return saved


def wake_skip_reason(entry: object) -> str:
    """Explain an ineligible snapshot without another native query."""
    if not isinstance(entry, dict) or not entry.get("identity"):
        return "未确认账号身份"
    status = entry.get("status") or {}
    if status.get("hard_stop") or status.get("workspace_credits_depleted"):
        return "工作区额度受限"
    short, week = status.get("short") or {}, status.get("week") or {}
    if week.get("used", 0) >= 100:
        return "周额度已耗尽"
    if short.get("used", 0) >= 100:
        return "5h 额度已耗尽"
    if entry.get("outcome") == "blocked":
        return "其他额度限制或服务拒绝"
    other = status.get("other", [])
    if (
        status.get("incomplete") is False and status.get("short") is None
        and isinstance(other, (list, tuple)) and (week or other)
        and all(isinstance(window, dict) and window.get("minutes") is not None for window in other)
    ):
        return "无 5h 额度窗口"
    if entry.get("outcome") != "running":
        return "额度窗口信息不足"
    reset, woken = short.get("reset"), entry.get("woken_window")
    if type(reset) is int and type(woken) is int and abs(reset - woken) < _RESET_CHANGE_SECONDS:
        return "本轮已确认唤醒"
    if short.get("used"):
        return "本轮 5h 已有用量"
    return "未确认新的满额 5h 窗口"


def _check_home(
    binary: str,
    directory: Path,
    state: RotationState,
    name: str,
    saved: dict,
    stop: threading.Event,
    report: Callable[[str, str | None], None],
    *,
    group: str | None = None,
    verify_target: Callable[[], None] | None = None,
) -> None:
    if verify_target is not None:
        verify_target()
    home = home_path(name)
    if stop.is_set() or codex_home_in_use(home, frontend_only=True):
        report("skipped", "查询已中断" if stop.is_set() else "Home 有活跃客户端")
        return
    state.load()
    if group is not None and name not in state.groups.get(group, ()):
        report("skipped", "Home 已移出查询时的轮换组")
        return
    previous = state.quota_version(name)
    entry = saved.get(name, {})
    entry = entry if isinstance(entry, dict) else {}
    observed = entry.get("checked_at")
    if entry.get("quota_revision") not in (None, previous[0]):
        report("skipped", "排队期间额度标记已更新")
        return
    now = int(time.time())
    if (
        not previous[1]
        and "wake_window" not in entry
        and type(observed) is int
        and 0 <= now - observed < _RECENT_SECONDS
        and type(entry.get("running_until")) is int
        and entry["running_until"] > now
    ):
        report("skipped", "短窗口已开始")
        return
    env = quota_env(home)
    with probe_connection(binary, env, reuse_daemon=False, quiet=True) as connection:
        client = WakeClient(connection, stop=stop)
        client.initialize(home)
        identity, snapshot = client.snapshot()
        if verify_target is not None:
            verify_target()
        now = int(time.time())
        if stop.is_set():
            report("skipped", "查询已中断")
            return
        if entry.get("identity") is not None and entry["identity"] != identity:
            report("skipped", "排队期间账号身份已变化")
            return
        workspace = state.block_reasons.get(name) == "workspace" or workspace_marker(
            home, previous[1], entry, identity,
        )
        _, _, reason = publish_status(state, name, previous, snapshot, now, workspace)
        if reason is not None:
            report("skipped", reason)
            return
        candidate = _queued_window(snapshot, entry, now) if entry.get("identity") == identity else None
        updated = save_snapshot(
            directory, saved, name, entry, identity, snapshot, now, quota_revision=previous[0] + 1,
            wake_window=candidate,
        )
        outcome = updated["outcome"]
        pending = updated["pending"]
        wake_window = candidate
        if (
            identity is None
            or (outcome != "ready" and wake_window is None)
            or (workspace and not snapshot.workspace_clear)
            or (type(pending) is int and 0 <= now - pending < 5 * 3600)
            or stop.is_set()
            or codex_home_in_use(home, frontend_only=True)
        ):
            if identity is None:
                why = "未确认账号身份"
            elif type(pending) is int and 0 <= now - pending < 5 * 3600:
                why = "仍有唤醒待核"
            elif stop.is_set():
                why = "查询已中断"
            elif codex_home_in_use(home, frontend_only=True):
                why = "Home 有活跃客户端"
            elif type(entry.get("wake_window")) is int and entry["wake_window"] == entry.get("woken_window"):
                why = "本轮已确认唤醒"
            else:
                why = wake_skip_reason(updated)
            report("skipped", why)
            return
        with temporary_runtime("wake-", home) as cwd:
            result = client.request(
                "thread/start",
                {
                    "ephemeral": True,
                    "cwd": cwd,
                    "environments": [],
                    "sandbox": "read-only",
                    "approvalPolicy": "never",
                    "developerInstructions": "Reply briefly to the greeting without using tools.",
                },
            )
            thread = result.get("thread")
            if (
                not isinstance(thread, dict)
                or thread.get("ephemeral") is not True
                or not isinstance(thread.get("id"), str)
            ):
                raise ProbeError("native thread is not ephemeral")
            if stop.is_set() or codex_home_in_use(home, frontend_only=True):
                report("skipped", "查询已中断" if stop.is_set() else "Home 有活跃客户端")
                return
            current_identity, before_send = client.snapshot()
            send_time = int(time.time())
            state.load()
            reason = None
            if current_identity != identity:
                reason = "发送前账号身份已变化"
            elif group is not None and name not in state.groups.get(group, ()):
                reason = "Home 已移出查询时的轮换组"
            elif state.quota_version(name)[0] != previous[0] + 1:
                reason = "发送前额度标记已更新"
            elif workspace and not before_send.workspace_clear:
                reason = "工作区额度受限"
            elif stop.is_set() or codex_home_in_use(home, frontend_only=True):
                reason = "查询已中断" if stop.is_set() else "Home 有活跃客户端"
            elif (before_send.outcome(send_time) != "ready"
                  and _queued_window(before_send, updated, send_time) is None):
                reason = "发送前额度窗口已改变"
            if reason:
                report("skipped", reason)
                return
            if verify_target is not None:
                verify_target()
            # Record before sending: a lost reply may still have started the window.
            report("pending", None)
            updated["pending"] = int(time.time())
            updated.pop("wake_window", None)
            updated.pop("wake_observed_at", None)
            write_auto_config(directory / "home-wake.json", saved)
            client.wake(thread["id"], on_sent=lambda: report("sent", None))
        after_identity, after = client.snapshot()
        if verify_target is not None:
            verify_target()
        if after_identity != identity:
            report("failed", "发送后账号身份已变化")
            return
        now = int(time.time())
        if after.outcome(now) == "running" and after.short is not None:
            updated.update(
                checked_at=now,
                status=asdict(after),
                outcome="running",
                running_until=after.short.reset,
                woken_window=after.short.reset,
                woken_at=now,
                pending=None,
            )
            write_auto_config(directory / "home-wake.json", saved)
            log_note(home, f"额度刷新后已唤醒 Home 刷新时间={after.short.reset}")
            report("confirmed", None)
        else:
            if after.outcome(now) == "blocked":
                publish_status(state, name, state.quota_version(name), after, now, workspace)
            report("failed", "已发送，未确认短窗口启动")


def wake_quota(
    binary: str, directory: Path, candidates: list[str], *,
    stop: threading.Event | None = None, on_progress: WakeProgress | None = None, wait: bool = False,
    group: str | None = None,
) -> None:
    """Wake eligible Homes serially, reporting actual send and confirmation separately."""
    stop = stop if stop is not None else threading.Event()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    state = RotationState(directory)
    for name in dict.fromkeys(candidates):
        if stop.is_set():
            break

        def report(status: str, reason: str | None) -> None:
            if on_progress is not None:
                on_progress(name, status, reason)
            if status == "skipped" and reason:
                with suppress(ValueError, OSError):
                    log_note(home_path(name), f"跳过唤醒 · {reason}")

        try:
            with quota_probe_lock(directory, stop=stop, wait=wait) as acquired:
                if acquired:
                    _check_home(
                        binary, directory, state, name, load_snapshots(directory), stop, report,
                        group=group,
                    )
                else:
                    report("skipped", "查询已中断" if stop.is_set() else "已有额度查询或 Home 操作")
        except (OSError, ProbeError, ValueError, WebSocketException) as error:
            detail = str(error) if isinstance(error, ProbeError) else type(error).__name__
            report("failed", detail)
            try:
                log_note(home_path(name), f"额度刷新后唤醒未完成 · {detail}")
            except ValueError:
                continue


def run_worker(binary: str, directory: Path, members: list[str]) -> None:
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    wake_quota(binary, directory, members, stop=stop, wait=True)


@contextmanager
def quota_probe_lock(
    directory: Path, *, stop: threading.Event | None = None, wait: bool = True,
) -> Generator[bool]:
    deadline = time.monotonic() + (2 if wait else 0)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / "home-wake.lock").open("a") as lock:
        while not (stop is not None and stop.is_set()):
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.05)
            else:
                yield True
                return
        yield False


def quota_env(home: Path) -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in (*ROTATION_OVERRIDES, "OPENAI_API_KEY")
    }
    return {**env, "CODEX_HOME": str(home)}


def schedule_wake(binary: str, directory: Path, candidates: list[str]) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, "-m", "codex_auto.home_wake", binary, str(directory), *candidates],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


if __name__ == "__main__":
    run_worker(sys.argv[1], Path(sys.argv[2]), sys.argv[3:])
