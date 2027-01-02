"""Recognize terminal Codex usage errors and parse the retry time in their message."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING

from codexdeck_management.session.store import find_history_dbs

from .execution_state import ExecutionState, selection
from .goal_handoff import QuotaPause
from .interrupted_tools import InterruptedTools
from .storage import latest_log_db, log_sequence

if TYPE_CHECKING:
    from .child_review import Review

_CLOCK = r"\d{1,2}:\d{2}\s*(?:[AP]M)?"
_DATE = r"[A-Za-z]{3}\s+\d{1,2}(?:st|nd|rd|th)?,\s+\d{4}\s+"
_ISO = r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:\d{2})?"
_AT = re.compile(rf"\btry again at\s+({_ISO}|(?:{_DATE})?{_CLOCK})", re.I)
_AFTER = re.compile(r"\btry again (?:in|after)\s+(\d+)\s+(seconds?|minutes?|hours?|days?)\b", re.I)
_UNITS = {"second": 1, "minute": 60, "hour": 3600, "day": 86400}
_WORKSPACE_HARD_STOPS = {
    "workspace_owner_credits_depleted",
    "workspace_member_credits_depleted",
    "workspace_owner_usage_limit_reached",
    "workspace_member_usage_limit_reached",
}
_WORKSPACE_ERROR = re.compile(
    r"^Your workspace is out of credits\b|^You hit your spend cap set (?:in|by)\b", re.I
)
_USAGE_ERROR = re.compile(r"^You['’]ve hit your usage limit\b", re.I)


def recovery_time(message: str, observed: datetime) -> int | None:
    """Codex formats date-free times in the server's local timezone."""
    match = _AT.search(message)
    if match:
        text = re.sub(r"(\d)(?:st|nd|rd|th)\b", r"\1", match[1], flags=re.I).strip()
        text = " ".join(text.split())
        if re.match(r"^\d{4}-", text):
            try:
                return int(datetime.fromisoformat(text).timestamp())
            except ValueError:
                return None
        for form in ("%b %d, %Y %I:%M %p", "%b %d, %Y %H:%M", "%I:%M %p", "%H:%M"):
            try:
                result = datetime.strptime(text.upper(), form)
            except ValueError:
                continue
            if result.year == 1900:
                result = datetime.combine(observed.date(), result.time())
                # Codex only omits the date for a reset on the same local day.
                # Preserve already-expired times, including the current minute.
            return (
                int(result.timestamp())
                if observed.tzinfo is None
                else int(result.replace(tzinfo=observed.tzinfo).timestamp())
            )
    match = _AFTER.search(message)
    if match:
        seconds = int(match[1]) * _UNITS[match[2].lower().rstrip("s")]
        if seconds <= 365 * 86400:
            return int((observed + timedelta(seconds=seconds)).timestamp())
    return None


@dataclass(frozen=True)
class QuotaFailure:
    thread_id: str
    cwd: Path
    until: int | None
    workspace: bool = False
    interrupted_turn: str | None = None
    model: str | None = None
    effort: str | None = None
    pause: QuotaPause | None = None
    children: Review | None = None
    sleeping: bool = False
    root_turn_id: str | None = None
    permissions: dict | None = None
    progressed: bool = False


@dataclass(frozen=True)
class LoggedQuota:
    until: int | None
    workspace: bool


def _read_quota(
    db: sqlite3.Connection, started_ns: int, thread_id: str | None, turn_id: str | None,
    *, after: int | None = None,
) -> LoggedQuota | None:
    seconds, nanos = divmod(started_ns, 1_000_000_000)
    # AUTOINCREMENT ids are an efficient lower bound for ordinary appends.
    table = "logs" if after is None else "logs NOT INDEXED"
    sql = (
        f"SELECT ts, feedback_log_body FROM {table} "
        "WHERE (ts, ts_nanos) >= (?, ?) AND target = 'codex_core::session::turn' "
        "AND feedback_log_body LIKE '%: Turn error: %'"
    )
    params = (seconds, nanos)
    if thread_id is not None:
        sql += " AND thread_id = ?"
        params += (thread_id,)
    if after is not None:
        sql += " AND id > ?"
        params += (after,)
    for stamp, body in db.execute(sql + " ORDER BY ts DESC, id DESC", params):
        context, _, message = body.partition(": Turn error: ")
        if turn_id is not None and not re.search(
            r'\bturn\.id="?' + re.escape(turn_id) + r'(?=["}\s])', context,
        ):
            continue
        message = message.split("\n", 1)[0]
        workspace = _WORKSPACE_ERROR.match(message) is not None
        if workspace or _USAGE_ERROR.match(message):
            return LoggedQuota(recovery_time(message, datetime.fromtimestamp(stamp)), workspace)
    return None


def read_exit_quota(
    home: Path, started_ns: int, *, thread_id: str | None = None, turn_id: str | None = None
) -> LoggedQuota | None:
    """Find a quota failure emitted by the native core during this invocation."""
    path = latest_log_db(home)
    if path is None:
        return None
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
            return _read_quota(db, started_ns, thread_id, turn_id)
    except sqlite3.Error:
        return None


def sqlite_version(path: Path) -> tuple:
    def version(file: Path) -> tuple:
        info = file.stat()
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns

    database = version(path)
    try:
        wal = version(path.with_name(path.name + "-wal"))
    except FileNotFoundError:
        wal = ()
    return database, wal


class QuotaLogReader:
    """Remember only a negative scan for the current window and turn."""

    def __init__(self, home: Path, started_ns: int):
        self.home = home
        self.started_ns = started_ns
        self.lock = Lock()
        self.key = None
        self.version = None
        self.sequence = None

    def read(self, thread_id: str, turn_id: str) -> LoggedQuota | None:
        with self.lock:
            path = latest_log_db(self.home)
            if path is None:
                self.key = None
                return None
            try:
                before = sqlite_version(path)
                key = (path, before[0][:2], thread_id, turn_id)
                if self.key == key and self.version == before:
                    return None
                with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
                    db.execute("BEGIN")
                    sequence = log_sequence(db)
                    after = None
                    if (self.key == key and self.sequence is not None and sequence is not None
                            and sequence > self.sequence):
                        after = self.sequence
                    result = _read_quota(db, self.started_ns, thread_id, turn_id, after=after)
                if result is None and before == sqlite_version(path):
                    self.key, self.version, self.sequence = key, before, sequence
                else:
                    self.key = None
                return result
            except (OSError, sqlite3.Error):
                self.key = None
                return None


def _gateway_error(value: object) -> bool:
    return isinstance(value, dict) and value.get("codexErrorInfo") in (
        "gatewaySpendLimitExceeded", "gateway_spend_limit_exceeded",
    )


def _quota_error(value: object) -> bool:
    if not isinstance(value, dict) or _gateway_error(value):
        return False
    category = value.get("codexErrorInfo")
    message = value.get("message")
    return (
        category in ("usageLimitExceeded", "usage_limit_exceeded")
        or _workspace_error(message)
        or (isinstance(message, str) and bool(_USAGE_ERROR.match(message)))
    )


def logged_account_quota(home: Path, thread_id: str, turn_id: str) -> bool:
    """Verify ambiguous native log or Goal evidence against the typed turn record."""
    try:
        paths = find_history_dbs(home)
        if not paths:
            return False
        with closing(sqlite3.connect(paths[0].as_uri() + "?mode=ro", uri=True, timeout=0.1)) as db:
            row = db.execute(
                "SELECT error_json FROM thread_turns WHERE thread_id=? AND turn_id=?",
                (thread_id, turn_id),
            ).fetchone()
        error = json.loads(row[0]) if row and row[0] else None
        return _quota_error(error)
    except (OSError, sqlite3.Error, ValueError):
        return False


def _workspace_error(message: object) -> bool:
    return isinstance(message, str) and (
        "your workspace is out of credits" in message.casefold()
        or bool(_WORKSPACE_ERROR.match(message))
    )


def _workspace_hard_stop(snapshot: object) -> bool:
    if not isinstance(snapshot, dict):
        return False
    reason = snapshot.get("rateLimitReachedType")
    return (isinstance(reason, str) and reason in _WORKSPACE_HARD_STOPS) or (
        snapshot.get("limitId") in (None, "codex") and snapshot.get("spendControlReached") is True
    )


def status_reset(result: object, now: float, *, workspace: bool) -> int | None:
    if not isinstance(result, dict):
        return None
    buckets = result.get("rateLimitsByLimitId")
    snapshot = buckets.get("codex") if isinstance(buckets, dict) else None
    if not isinstance(snapshot, dict):
        snapshot = result.get("rateLimits")
    if not isinstance(snapshot, dict):
        return None
    windows = [
        snapshot[key] for key in ("primary", "secondary") if isinstance(snapshot.get(key), dict)
    ]
    if workspace or _workspace_hard_stop(snapshot):
        candidates = [window for window in windows if window.get("windowDurationMins") == 300]
    else:
        candidates = [
            window
            for window in windows
            if type(window.get("usedPercent")) is int and window["usedPercent"] >= 100
        ]
    resets = [window.get("resetsAt") for window in candidates]
    if not resets or any(
        type(reset) is not int or not now < reset < 253402214400 for reset in resets
    ):
        return None
    # Both rolling windows can be exhausted. The later one controls availability.
    return max(resets)


def _main_thread(thread: dict) -> bool:
    source = thread.get("source")
    return (
        not thread.get("parentThreadId")
        and not thread.get("attachedThreadParentId")
        and not thread.get("ephemeral")
        and thread.get("threadSource") not in (
            "subagent", "subAgent", "guardian_review", "guardianReview", "tui_side_chat", "tuiSideChat",
        )
        and not (isinstance(source, dict) and ("subAgent" in source or "subagent" in source))
    )


def _nonempty_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _model_item(item: object, thread: str) -> bool:
    if not isinstance(item, dict) or not _nonempty_text(item.get("id")):
        return False
    kind = item.get("type")
    if kind in ("agentMessage", "plan"):
        return _nonempty_text(item.get("text"))
    if kind == "reasoning":
        return any(
            isinstance(parts, list) and any(map(_nonempty_text, parts))
            for parts in (item.get("summary"), item.get("content"))
        )
    if item.get("status") != "completed":
        return False
    if kind == "commandExecution":
        return item.get("source") in ("agent", "unifiedExecStartup", "unifiedExecInteraction")
    if kind == "collabAgentToolCall":
        return item.get("senderThreadId") == thread
    return kind in ("fileChange", "mcpToolCall", "dynamicToolCall")


class TurnEvents(ExecutionState):
    """Track only threads opened by this native TUI connection."""

    def __init__(
        self, *, observe_only: bool = False,
        logged_failure: Callable[[str, str], LoggedQuota | None] | None = None,
    ) -> None:
        self.observe_only = observe_only
        self.logged_failure = logged_failure
        self.requests: dict[int | str, tuple[str, str | None, int]] = {}
        self.selection = 0
        self.bound_at = 0
        self.active: tuple[str, Path] | None = None
        self.open_threads: dict[str, Path] = {}
        self.goal_thread: str | None = None
        super().__init__()
        self.running_turn: str | None = None
        self.last_turn: str | None = None
        self.user_interrupt: str | None = None
        self.workspace_blocked = False
        self.gateway_blocked = False
        self.goal_limited = False
        self.typed_terminal_errors = False
        self.rotating = False
        self.withhold = False

        self.tools = InterruptedTools()
        self.warn_interaction = False

    @property
    def pending_interaction(self):
        return self.tools.pending() or self.unverified_overrides()

    def turn_metadata(self, turn: dict, *, new: bool):
        super().turn_metadata(turn, new=new)
        if new:
            self.tools = InterruptedTools()
        items = turn.get("items")
        if isinstance(items, list):
            for item in items:
                self.tools.item(item)

    def _failure(self, *args, **kwargs):
        if self.pending_interaction and not self.observe_only:
            self.rotating = self.withhold = False
            self.warn_interaction = not self.tools.warned
            self.tools.warned = True
            return None
        return QuotaFailure(
            *args, **kwargs, model=self.model, effort=self.effort,
            sleeping=self.sleeping, root_turn_id=self.root_turn_id,
            permissions=dict(self.permissions) or None,
            progressed=self.progressed,
        )

    def client(self, message: dict) -> None:
        method, request_id = message.get("method"), message.get("id")
        params = message.get("params")
        thread_id = params.get("threadId") if isinstance(params, dict) else None
        if method in ("thread/start", "thread/resume", "thread/fork"):
            self.selection += 1
        if method in ("thread/goal/set", "turn/start", "turn/steer"):
            if isinstance(thread_id, str) and thread_id in self.open_threads:
                self.selection += 1
                self.bound_at = self.selection
                if self.active is None or self.active[0] != thread_id:
                    self.goal_thread = None
                    self.active = (thread_id, self.open_threads[thread_id])
                    self.running_turn = self.user_interrupt = None
                    self.last_turn = None
                    self.tools = InterruptedTools()
                    self.gateway_blocked = self.goal_limited = False
                    super().__init__()
                if method == "thread/goal/set":
                    self.goal_thread = thread_id
        if (
            method == "turn/interrupt"
            and self.active is not None
            and isinstance(params, dict)
            and params.get("threadId") == self.active[0]
            and isinstance(params.get("turnId"), str)
            and (self.last_turn is None or params["turnId"] == self.last_turn)
        ):
            self.user_interrupt = params["turnId"]
        active_turn_request = (
            method in ("turn/start", "turn/steer")
            and self.active is not None
            and isinstance(params, dict)
            and params.get("threadId") == self.active[0]
        )
        update = method == "thread/settings/update" and self.active and thread_id == self.active[0]
        if request_id is not None and (update or (active_turn_request and method == "turn/start")):
            self.pending[request_id] = selection(params)
            self.remember_overrides(request_id, params)
            if method == "turn/start" and params.get("turnTrigger") == "daemon_recovery":
                self.pending[request_id]["daemon"] = True
            override = params.get("effort") is not None or params.get("collaborationMode")
            if method == "turn/start" and not override:
                self.pending[request_id].pop("effort", None)
        if self.observe_only and active_turn_request and method == "turn/start" and self.rotating:
            self.rotating = self.workspace_blocked = False
        if request_id is not None and (
            active_turn_request or update
            or method in ("thread/start", "thread/resume", "thread/fork", "account/rateLimits/read")
        ):
            self.requests[request_id] = (method, thread_id, self.selection)

    def server(self, message: dict, observed: datetime) -> QuotaFailure | None:
        self.withhold = self.warn_interaction = False
        method = message.get("method")
        params = message.get("params")
        rolling = method == "account/rateLimits/updated" and isinstance(params, dict)
        notification_stop = rolling and _workspace_hard_stop(params.get("rateLimits"))
        if self.rotating:
            self.withhold = notification_stop
            return None
        if self.active and isinstance(params, dict) and params.get("threadId") == self.active[0]:
            self.tools.observe(method, params, message.get("id"), self.running_turn)
        # Requests in opposite directions may legally reuse a JSON-RPC ID.
        if method is not None and "id" in message:
            return None
        result = message.get("result")
        request, owner, sequence = self.requests.pop(message.get("id"), (None, None, 0))
        selected = self.pending.get(message.get("id"))
        reply_turn = result.get("turn") if isinstance(result, dict) else None
        if (
            selected is not None and self.active and owner == self.active[0]
            and sequence == self.bound_at and isinstance(result, dict)
            and (
                request == "thread/settings/update"
                or (
                    isinstance(reply_turn, dict) and isinstance(reply_turn.get("id"), str)
                    and self.running_turn in (None, reply_turn["id"])
                )
            )
        ):
            self.permissions.update(selected.get("permissions", {}))
            self.settings(selected, message["id"])
            if selected.get("daemon") and self.running_turn:
                self.daemon_turn = self.running_turn
        else:
            self.pending.pop(message.get("id"), None)
        if request in ("thread/start", "thread/resume", "thread/fork") and isinstance(result, dict):
            thread = result.get("thread")
            if (
                isinstance(thread, dict) and isinstance(thread.get("id"), str)
                and _main_thread(thread)
                and (request != "thread/resume" or not owner or owner == thread["id"])
            ):
                cwd = thread.get("cwd") or result.get("cwd")
                if isinstance(cwd, str) and Path(cwd).is_absolute():
                    tid = thread["id"]
                    self.open_threads[tid] = Path(cwd)
                    # A late open response cannot take focus from a newer user action.
                    if sequence >= self.bound_at:
                        self.bound_at = sequence
                        if self.active is None or self.active[0] != tid:
                            self.goal_thread = None
                            super().__init__()
                            self.running_turn = self.user_interrupt = None
                            self.last_turn = None
                            self.tools = InterruptedTools()
                            self.gateway_blocked = self.goal_limited = False
                        self.active = (tid, Path(cwd))
                        self.observe_permissions(result, snapshot=True)
                        self.settings(selection(result, "reasoningEffort"))
                        if self.running_turn is None:
                            for turn in reversed(thread.get("turns") or []):
                                if isinstance(turn, dict) and turn.get("status") == "inProgress":
                                    self.running_turn = self.last_turn = turn.get("id")
                                    self.turn_metadata(turn, new=True)
                                    break

        if (
            method == "thread/settings/updated"
            and self.active is not None
            and isinstance(params, dict)
            and params.get("threadId") == self.active[0]
            and isinstance(params.get("threadSettings"), dict)
        ):
            self.observe_settings(params["threadSettings"])

        if (
            request == "turn/start" and isinstance(result, dict)
            and self.active is not None and owner == self.active[0]
            and sequence == self.bound_at and self.running_turn is None
        ):
            turn = result.get("turn")
            if isinstance(turn, dict) and turn.get("status") == "inProgress" and isinstance(turn.get("id"), str):
                self.turn_metadata(turn, new=True)
                if selected and selected.get("daemon"):
                    self.daemon_turn = turn["id"]
                self.running_turn = self.live_turn = turn["id"]
                self.last_turn = turn["id"]
                self.gateway_blocked = self.goal_limited = False

        rpc_error = message.get("error")
        if (
            self.active is not None
            and request in ("turn/start", "turn/steer")
            and owner == self.active[0]
        ):
            if sequence == self.bound_at and _gateway_error(rpc_error):
                self._block_gateway()
                return None
            if sequence == self.bound_at and _quota_error(rpc_error):
                self.rotating = self.withhold = True
                return self._failure(
                    *self.active,
                    recovery_time(str(rpc_error.get("message") or ""), observed),
                    workspace=_workspace_error(rpc_error.get("message")),
                )

        read_stop = (
            request == "account/rateLimits/read"
            and isinstance(result, dict)
            and _workspace_hard_stop(result.get("rateLimits"))
        )
        if (notification_stop or read_stop) and not self.gateway_blocked:
            self.workspace_blocked = True
            # Only suppress the notification. RPC replies must reach the native client.
            self.withhold = self.active is not None and notification_stop
        if self.workspace_blocked and self.active is not None and self.running_turn is None:
            self.rotating = True
            return self._failure(*self.active, None, workspace=True)
        if notification_stop or read_stop:
            return None

        if (
            self.active is None
            or not isinstance(params, dict)
            or params.get("threadId") != self.active[0]
        ):
            return None
        if method == "thread/goal/updated":
            goal = params.get("goal")
            if isinstance(goal, dict) and goal.get("threadId") == self.active[0]:
                if goal.get("status") == "active":
                    self.goal_thread = self.active[0]
                elif goal.get("status") == "usageLimited" and self.goal_thread == self.active[0]:
                    if self.gateway_blocked:
                        return None
                    # The native Goal pause can precede the typed terminal error.
                    if self.running_turn is not None or self.typed_terminal_errors:
                        self.goal_limited = True
                    else:
                        self.rotating = True
                        return self._failure(*self.active, None)
                elif goal.get("status") in ("complete", "paused", "blocked"):
                    self.goal_thread = None
                    self.goal_limited = False
        if method == "thread/goal/cleared":
            self.goal_thread = None
            self.goal_limited = False
        error = params.get("error")
        turn = params.get("turn")
        if method == "turn/started" and isinstance(turn, dict) and isinstance(turn.get("id"), str):
            self.turn_metadata(turn, new=turn["id"] != self.last_turn)
            if turn["id"] != self.last_turn:
                self.gateway_blocked = self.goal_limited = False
                # A replayed start for the in-progress turn in a resume snapshot
                # cannot establish that its old items came from this connection.
                self.live_turn = turn["id"]
            self.running_turn = turn["id"]
            self.last_turn = turn["id"]
            return None
        if self.running_turn and params.get("turnId") == self.running_turn:
            self.sleep_event(method, params.get("item"))
            # A start or resume acknowledgement can precede an immediate quota error.
            if not self.progressed and self.live_turn == self.running_turn != self.user_interrupt:
                if method in (
                    "item/agentMessage/delta", "item/reasoning/summaryTextDelta",
                    "item/reasoning/textDelta",
                ):
                    self.progressed = _nonempty_text(params.get("itemId")) and _nonempty_text(
                        params.get("delta")
                    )
                elif method == "item/completed":
                    self.progressed = _model_item(params.get("item"), self.active[0])
        if method in ("error", "turn/completed") and self.last_turn is not None:
            reported = turn.get("id") if isinstance(turn, dict) else params.get("turnId")
            if reported and reported != self.last_turn:
                return None
        if (
            method == "error" and params.get("willRetry") is False
            and isinstance(params.get("turnId"), str)
            and _gateway_error(error)
        ):
            self._block_gateway()
            return None
        if method == "error" and params.get("willRetry") is False and _quota_error(error):
            turn_id = params.get("turnId")
            if isinstance(turn_id, str):
                self.rotating = self.withhold = True
                text = error.get("message")
                return self._failure(
                    *self.active, recovery_time(str(text or ""), observed),
                    workspace=self.workspace_blocked or _workspace_error(text),
                    interrupted_turn=turn_id if self.user_interrupt != turn_id else None,
                )
        if method != "turn/completed" or not isinstance(turn, dict):
            return None
        turn_id = turn.get("id")
        if not isinstance(turn_id, str):
            return None
        self.turn_metadata(turn, new=False)
        was_running = turn_id == self.running_turn
        was_live = was_running and self.live_turn == turn_id != self.user_interrupt
        if was_running:
            self.running_turn = self.live_turn = None
        prior = None
        error = turn.get("error")
        status = turn.get("status")
        if status == "failed" and _gateway_error(error):
            self._block_gateway()
        if self.gateway_blocked or _gateway_error(error):
            return None
        if (
            not _quota_error(error) and was_running
            and status in ("completed", "failed", "interrupted") and self.logged_failure is not None
        ):
            prior = self.logged_failure(self.active[0], turn_id)
        until = prior.until if prior is not None else None
        workspace = self.workspace_blocked or (prior is not None and prior.workspace)
        # Native Codex can close a quota-stopped turn with a regular completion.
        quota_failed = status in ("completed", "failed", "interrupted") and (
            _quota_error(error) or prior is not None
            or (was_running and error is None and self.goal_limited)
            or (status != "completed" and error is None and self.workspace_blocked and was_running)
        )
        if not quota_failed and not (self.workspace_blocked and self.running_turn is None):
            items = turn.get("items")
            if (
                not self.progressed and was_live
                and status == "completed" and error is None and isinstance(items, list)
            ):
                self.progressed = any(_model_item(item, self.active[0]) for item in items)
            return None
        self.rotating = True
        self.withhold = True
        if _quota_error(error):
            parsed = recovery_time(str(error.get("message") or ""), observed)
            if parsed is not None:
                until = parsed
            workspace = workspace or _workspace_error(error.get("message"))
        return self._failure(
            *self.active,
            until,
            workspace=workspace,
            interrupted_turn=turn_id if quota_failed and self.user_interrupt != turn_id else None,
        )

    def _block_gateway(self) -> None:
        self.gateway_blocked = True
        self.workspace_blocked = self.goal_limited = False
        self.goal_thread = None
