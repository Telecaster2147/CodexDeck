"""Run the native TUI and rotate between independent Codex Homes."""

from __future__ import annotations

import json
import os
import shlex
import signal
import sqlite3
import subprocess
import sys
import termios
import time
import uuid
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import replace
from datetime import datetime
from functools import partial
from pathlib import Path
from queue import Empty
from threading import Thread

from . import session_sync, terminal_guard
from .child_review import Review, review_now
from .cli import (
    DefaultHomeSnapshot,
    load_default_home,
    load_settings,
    normalize_resume_args,
    parse_wrapper_args,
    print_help,
    resolve_real_codex,
    save_rotated_default,
    should_wrap,
    split_codex_args,
)
from .config_sync import automatic as sync_preferences
from .config_ui import run_config, run_home_picker
from .constants import SESSIONS_MODULE
from .goal_handoff import QuotaPause, same_completion
from .handoff import Handoff
from .homes import DEFAULT_HOME, active_home, home_label, home_path, list_homes
from .local_server import (
    can_resume,
    ensure_local_daemon,
    native_server,
    read_status_reset,
    resume_model_support,
    supports_resume_model,
)
from .model_probe import Support
from .processes import restore_terminal, terminate_process_tree
from .project_trust import (
    carry_project_trust,
    ensure_cwd_trust,
    sync_project_trust,
    trust_cwd_enabled,
)
from .quota import refresh_rotation_quota, run_quota
from .quota_events import QuotaFailure, logged_account_quota, read_exit_quota
from .quota_recheck import pending_rechecks, recheck_expired, schedule_expired_recheck
from .recovery_policy import load_policy
from .resume_coordinator import ResumeCoordinator
from .rotation import (
    ROTATION_OVERRIDES,
    RotationState,
    rotation_blocker,
    rotation_home_exists,
    rotation_order,
)
from .rotation_window import RotationWindow
from .show import home_indicator, run_list, run_show
from .space import deduplicate_installs, run_dedup
from .storage import log_note, prune_auto_log
from .watch import run_watch

EXHAUSTED = 3
RESUME_FAILED = 4


class _RouteChanged(Exception):
    """The prepared target is no longer first, but can be reconsidered later."""


class ResumeRejected(Exception):
    """A rotated frontend exited after the native server rejected its resume."""


def _child_env(home: Path) -> dict[str, str]:
    return {**os.environ, "CODEX_HOME": str(home)}


def _native_status(returncode: int) -> int:
    return returncode if returncode >= 0 else 128 - returncode


def _mark_exhausted(
    state: RotationState, name: str, home: Path, until: int | None, *, workspace: bool = False,
    quiet: bool = False,
) -> None:
    state.mark_blocked(name, until, workspace=workspace)
    log_note(home, f"Home 额度耗尽 恢复时间={until}")
    if quiet:
        return
    indicator = home_indicator(state, name, time.time(), stream=sys.stderr)
    print(f"[codex-auto] {name} {indicator}", file=sys.stderr)


def _record_exit_quota(
    binary: str,
    state: RotationState,
    name: str,
    home: Path,
    started_ns: int,
    fallback: QuotaFailure | None = None,
) -> None:
    # The Home log contains concurrent windows and subagents. Only the
    # connection-scoped observer can attribute a quota error to this window.
    observed = fallback
    if observed is None:
        return
    until = observed.until
    if until is None:
        until = read_status_reset(binary, _child_env(home), workspace=observed.workspace)
    _mark_exhausted(state, name, home, until, workspace=observed.workspace)


def _run_observed_native(
    binary: str, args: list[str], state: RotationState, name: str, home: Path
) -> int:
    started_ns = time.time_ns()
    code, observed = _run_session(binary, args, home, rotate=False)
    _record_exit_quota(binary, state, name, home, started_ns, observed)
    return code


def _run_session(
    real_codex: str,
    args: list[str],
    home: Path,
    *,
    resume_goal: str | None = None,
    interrupted_turn: str | None = None,
    rotate: bool = True,
    before_handoff: Callable[[], None] | None = None,
    trust_source: Path | None = None,
    on_thread_opened: Callable[[], None] | None = None,
    resume_model: tuple[str, str | None] | None = None,
    child_report: Review | None = None,
    pause: QuotaPause | None = None,
    coordinator: ResumeCoordinator | None = None,
    window: RotationWindow | None = None,
) -> tuple[int, QuotaFailure | None]:
    reconnect = window is not None and window.process is not None
    terminal = window.terminal if reconnect else (
        termios.tcgetattr(sys.stdin.fileno()) if sys.stdin.isatty() else None
    )
    retaining = False
    env = _child_env(home)
    handlers = {}

    def stop(signum, _frame):
        raise SystemExit(128 + signum)

    options, positionals = split_codex_args(args)
    manual_thread = None
    if resume_goal is None and len(positionals) > 1 and positionals[0] == "resume":
        try:
            manual_thread = str(uuid.UUID(positionals[1]))
        except ValueError:
            pass
    explicit_model = any(
        option[0].split("=", 1)[0] in {"--model", "-m", "--profile", "-p", "--config", "-c"}
        or option[0].startswith(("-m", "-p", "-c")) and not option[0].startswith("--")
        for option in options
    )
    prepared_model = None
    warnings: list[str] = []
    if resume_goal is None and manual_thread is None:
        session_sync.refresh(home)
    if manual_thread:
        prepared_model = _prepare_manual_resume(
            real_codex, home, manual_thread, explicit_model, warnings=warnings,
        )

    def before_resume(thread_id: str) -> tuple[str, str | None] | None:
        if thread_id in (resume_goal, manual_thread):
            return prepared_model if thread_id == manual_thread else None
        return _prepare_manual_resume(
            real_codex, home, thread_id, explicit_model, warnings=warnings,
        )

    auto_trust = trust_cwd_enabled()

    def before_trust_check(cwd: Path) -> None:
        if auto_trust:
            ensure_cwd_trust(real_codex, home, cwd)
        elif trust_source is not None:
            carry_project_trust(real_codex, trust_source, home, cwd)
        elif manual_thread is None:
            sync_project_trust(real_codex)

    if trust_source is not None or auto_trust:
        cwd = None if auto_trust else Path.cwd()
        for option in options:
            flag, _, value = option[0].partition("=")
            if flag in {"--cd", "-C"}:
                value = option[1] if len(option) == 2 else value
                if value:
                    cwd = Path.cwd() / value
            elif flag.startswith("-C") and not flag.startswith("--"):
                cwd = Path.cwd() / flag[2:]
        # A resume picker can start in a different directory from its selection.
        if cwd is not None:
            before_trust_check(cwd)
    def scan_installs() -> None:
        try:
            deduplicate_installs(home)
        except (OSError, ValueError, RuntimeError) as error:
            log_note(home, f"安装文件去重未完成 · {type(error).__name__}")

    frontend = guard = None
    install_scan = None
    try:
        for sig in (signal.SIGTERM, signal.SIGHUP):
            handlers[sig] = signal.signal(sig, stop)
        ensure_local_daemon(real_codex, env)
        scan_thread = Thread(target=scan_installs, name="install-dedup")
        scan_thread.start()
        install_scan = scan_thread
        with native_server(
            real_codex,
            env,
            resume_goal=resume_goal,
            interrupted_turn=interrupted_turn,
            rotate=rotate,
            before_trust_check=before_trust_check,
            before_resume=before_resume,
            on_thread_opened=on_thread_opened,
            resume_model=resume_model,
            **({"window": window} if window is not None else {}),
        ) as (
            socket,
            bridge,
        ):
            if rotate and resume_goal:
                bridge.goal.automatic = True
                if trust_source is not None:
                    bridge.goal.completion_check = partial(same_completion, trust_source, home, resume_goal)
            if coordinator:
                bridge.goal.coordinator = coordinator
            if (rotate and pause and resume_goal == pause.thread and interrupted_turn == pause.turn
                    and trust_source == pause.source):
                bridge.goal.pause_check = partial(pause.matches, home)
            if (rotate and resume_goal and trust_source is not None and trust_source != home
                    and load_policy().review_children):
                bridge.goal.handoff_summary = child_report.text if child_report else ""
                bridge.handoff = Handoff(
                    trust_source, home, resume_goal,
                    lambda: _run_resume_tool(
                        real_codex, home, ["repair-spawn-index", resume_goal, "-e"], timeout=30,
                    ),
                    reported=child_report.reported if child_report else frozenset(),
                    since=child_report.since if child_report else None,
                )
            # Trust and daemon checks may have taken time. The retained TUI has
            # not seen this bridge yet, so a changed route is safe to abandon.
            if before_handoff is not None:
                before_handoff()
            try:
                if window is not None:
                    window.publish(bridge)
                if reconnect:
                    frontend, guard = window.process, window.guard
                else:
                    frontend_env = {**env, "CODEXDECK_MANAGED": "1"}
                    frontend_env.pop("CODEXDECK_ROTATION_GROUP", None)
                    if group_name := getattr(window, "rotation_group", None):
                        frontend_env["CODEXDECK_ROTATION_GROUP"] = group_name
                    frontend_env.pop("CODEXDECK_PRIVATE_BRIDGE", None)
                    if getattr(bridge, "daemon_socket", False) is None:
                        frontend_env["CODEXDECK_PRIVATE_BRIDGE"] = str(socket)
                    frontend = subprocess.Popen(
                        [real_codex, "--remote", f"unix://{socket}", *args],
                        env=frontend_env,
                    )
                    if terminal is not None:
                        try:
                            guard = terminal_guard.start(frontend.pid)
                        except (OSError, RuntimeError) as error:
                            log_note(home, f"终端断开保护无法启动 · {error}")
                if resume_goal is not None:
                    action = "原窗口重连" if reconnect else "自动续接窗口已启动"
                    log_note(home, f"{action} · 会话={resume_goal} PID={frontend.pid}")
                handlers[signal.SIGINT] = signal.signal(signal.SIGINT, signal.SIG_IGN)
                while rotate:
                    if (reconnect or coordinator) and bridge.goal.rejected and frontend.poll() is None:
                        retaining = reconnect
                        raise ResumeRejected(resume_goal)
                    try:
                        failure = bridge.failures.get(timeout=0.15)
                        # Final errors can precede durable turn completion on the source.
                        if failure.effort == "persistent" and failure.interrupted_turn:
                            bridge.terminal_receipt.wait(3)
                        reviewed = bridge.collect_children(failure) if load_policy().review_children else failure
                        if window is not None and bridge.recoverable and frontend.poll() is None:
                            window.retain(frontend, guard, terminal, handlers[signal.SIGINT])
                            retaining = True
                        return EXHAUSTED, reviewed
                    except Empty:
                        if frontend.poll() is not None:
                            break
                if not rotate:
                    frontend.wait()
            finally:
                if not retaining:
                    if window is not None:
                        window.release()
                    terminal_guard.close(guard)
                    running = frontend is not None and frontend.poll() is None
                    if running and frontend is not None:
                        terminate_process_tree(frontend, 3.0)
                    restore_terminal(terminal, leave_alt_screen=running)
                    for warning in warnings:
                        print(f"[codex-auto] {warning}", file=sys.stderr)
        # Look up only the last observed turn of this window. Explicit normal
        # exits do not initiate automatic recovery.
        if frontend.returncode and (events := getattr(bridge, "last_events", None)):
            if (
                events.active and events.last_turn and events.user_interrupt != events.last_turn
                and not getattr(events, "pending_interaction", False)
                and not getattr(events, "gateway_blocked", False)
                and (
                    not getattr(events, "typed_terminal_errors", False)
                    or logged_account_quota(home, events.active[0], events.last_turn)
                )
            ):
                observed = read_exit_quota(
                    home, bridge.last_started_ns,
                    thread_id=events.active[0], turn_id=events.last_turn,
                )
                if observed:
                    failure = QuotaFailure(
                        *events.active, observed.until, workspace=observed.workspace,
                        interrupted_turn=events.last_turn, model=events.model, effort=events.effort,
                        sleeping=getattr(events, "sleeping", False),
                        root_turn_id=getattr(events, "root_turn_id", None),
                        permissions=getattr(events, "permissions", None),
                        progressed=getattr(events, "progressed", False),
                    )
                    bridge.failures.put(failure)
        if not rotate:
            observed = None
            while not bridge.failures.empty():
                observed = bridge.failures.get_nowait()
            return _native_status(frontend.returncode), observed
        try:
            return EXHAUSTED, bridge.failures.get_nowait()
        except Empty:
            if resume_goal is not None and not bridge.goal.resumed:
                log_note(home, f"自动续接窗口未打开原会话 · 会话={resume_goal} 退出码={frontend.returncode}")
                raise ResumeRejected(resume_goal) from None
            return _native_status(frontend.returncode), None
    finally:
        try:
            if install_scan is not None:
                install_scan.join()
        finally:
            for sig, handler in handlers.items():
                if not retaining or sig != signal.SIGINT:
                    signal.signal(sig, handler)


def _resume_args(failure: QuotaFailure, source: Path, target: Path) -> list[str] | None:
    try:
        thread_id = str(uuid.UUID(failure.thread_id))
    except ValueError:
        return None
    pattern = f"rollout-*-{thread_id}.jsonl"
    source_root = source / "sessions"
    target_root = target / "sessions"
    shared_root = source_root.resolve()
    source_files = {
        path.resolve() for path in shared_root.rglob(pattern) if path.is_file()
    }
    if len(source_files) != 1:
        return None
    if target_root.resolve() == shared_root:
        path = next(iter(source_files))
        if source_root.resolve() != shared_root or not path.is_file():
            return None
    else:
        target_files = {
            path.resolve() for path in target_root.rglob(pattern) if path.is_file()
        }
        if source_files != target_files:
            return None
    return ["--cd", str(failure.cwd), "resume", thread_id]


class _MaintenanceBusy(ValueError):
    """All targets share the same mutation lock."""


def _run_resume_tool(
    binary: str, home: Path, command: list[str], *, timeout: int,
) -> bool:
    try:
        result = subprocess.run(
            [
                sys.executable, "-m", SESSIONS_MODULE, "--codex-bin", binary,
                "--codex-home", str(home), *command,
            ],
            env={**_child_env(home), "CODEXDECK_RESUME_TOOL": "1"},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        log_note(home, f"会话恢复准备失败 · {command[0]} · {type(error).__name__}")
        return False
    lines = (result.stdout or "").splitlines()
    if lines or result.returncode:
        detail = " | ".join(lines[-12:])[-4000:]
        log_note(home, f"codex-sessions {command[0]} · 退出码 {result.returncode} · {detail}")
    if result.returncode == os.EX_TEMPFAIL:
        raise _MaintenanceBusy("本地会话维护或额度查询仍在进行")
    return result.returncode == 0


def _ensure_resume(binary: str, destination: Path, failure: QuotaFailure) -> bool:
    env = _child_env(destination)
    if not can_resume(binary, env, failure):
        log_note(destination, "正在对齐会话索引")
        if not _run_resume_tool(binary, destination, ["align", "-e"], timeout=180):
            return False
        if not can_resume(binary, env, failure):
            return False
    return _run_resume_tool(
        binary, destination, ["repair-spawn-index", failure.thread_id, "-e"], timeout=60,
    )


def _prepare_resume(binary: str, home: Path, failure: QuotaFailure, *, strict: bool) -> bool:
    sync_project_trust(binary)
    session_sync.refresh(home, thread_id=failure.thread_id)
    indexed = _ensure_resume(binary, home, failure)
    synced = _sync_resume_goal(binary, home, failure.thread_id) if indexed or not strict else False
    if indexed or not strict:
        from codexdeck_management.thread_names import prepare
        try:
            prepare(home, failure.thread_id)
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
            log_note(home, f"恢复前名称同步未完成 · {failure.thread_id} · {type(error).__name__}")
    return indexed and synced


def _compatible_model(
    binary: str, home: Path, model: str | None, effort: str | None, *, quiet: bool = False,
) -> tuple[str, str | None] | None:
    if not model:
        return None
    if supports_resume_model(binary, _child_env(home), model, effort):
        return model, effort
    selection = " / ".join(filter(None, (model, effort)))
    notice = f"{home_label(home)} 不支持 {selection}，使用该 Home 的默认模型设置。"
    if quiet:
        log_note(home, notice)
    else:
        print(f"[codex-auto] {notice}", file=sys.stderr)
    return None


def _saved_resume_model(home: Path, thread_id: str) -> tuple[str | None, str | None]:
    pattern = f"rollout-*-{thread_id}.jsonl"
    files = [path for folder in ("sessions", "archived_sessions")
             for path in (home / folder).rglob(pattern) if path.is_file()]
    if len(files) != 1:
        return None, None
    # Read backward so large rollouts do not need to be loaded in memory.
    with files[0].open("rb") as stream:
        end = stream.seek(0, os.SEEK_END)
        tail = b""
        while end:
            start = max(0, end - 65536)
            stream.seek(start)
            lines = (stream.read(end - start) + tail).split(b"\n")
            tail = lines.pop(0) if start else b""
            for raw in reversed(lines):
                if b'"turn_context"' not in raw[:256]:
                    continue
                try:
                    row = json.loads(raw)
                    payload = row.get("payload")
                    if (row.get("type") == "turn_context" and isinstance(payload, dict)
                            and isinstance(payload.get("model"), str)):
                        effort = payload.get("effort")
                        return payload["model"], effort if isinstance(effort, str) else None
                except (ValueError, AttributeError):
                    continue
            end = start
    return None, None


def _prepare_manual_resume(
    binary: str, home: Path, raw_thread: str, explicit_model: bool, *, warnings: list[str] | None = None,
) -> tuple[str, str | None] | None:
    try:
        thread_id = str(uuid.UUID(raw_thread))
        if not _prepare_resume(binary, home, QuotaFailure(thread_id, Path.cwd(), None), strict=False):
            log_note(home, f"恢复前未能完成会话对齐 会话={thread_id}")
            if warnings is not None:
                warnings.append(f"会话 {thread_id} 的恢复前对齐未完成，请查看 codex-auto.log。")
        if not explicit_model:
            model, effort = _saved_resume_model(home, thread_id)
            chosen = _compatible_model(binary, home, model, effort, quiet=True)
            if effort == "persistent" and not chosen and warnings is not None:
                warnings.append("无法确认目标模型支持 Persistent，请在继续前核对模型和推理强度。")
            return chosen
    except (OSError, ValueError) as error:
        log_note(home, f"恢复前未能完成会话对齐 会话={raw_thread} · {type(error).__name__}")
        if warnings is not None:
            warnings.append(f"会话 {raw_thread} 的恢复前对齐未完成，请查看 codex-auto.log。")
    return None


def _sync_resume_goal(binary: str, destination: Path, thread_id: str) -> bool:
    return _run_resume_tool(binary, destination, ["sync-goal", thread_id], timeout=60)


def _report_exhausted(state: RotationState, members: list[str]) -> int:
    now = time.time()
    for name in members:
        print(f"  {name} {home_indicator(state, name, now, stream=sys.stderr)}", file=sys.stderr)
    known = [
        until
        for name, until in state.blocked.items()
        if name in members and until is not None and until > now
    ]
    if known:
        earliest = datetime.fromtimestamp(min(known)).astimezone().strftime("%Y-%m-%d %H:%M %Z")
        print(f"  最早恢复 · {earliest}", file=sys.stderr)
    if any(state.pending_version(name, now) is not None for name in members):
        print("[codex-auto] 组内仍有未确认的到期额度。", file=sys.stderr)
    log_note(state.path.parent, "未找到可轮换 Home")
    print("[codex-auto] 组内没有可继续轮换的 Home，已停止。", file=sys.stderr)
    return EXHAUSTED


def _save_rotated_home(
    directory: Path, snapshot: DefaultHomeSnapshot, source: str, name: str, home: Path, group: str,
) -> None:
    try:
        save_rotated_default(directory, snapshot, source=source, target=name, group=group)
    except (OSError, ValueError) as error:
        log_note(home, f"无法保存自动切换后的默认 Home：{type(error).__name__}")
    session_sync.request(home)


def _verify_route(
    state: RotationState, group: str, origin: str, excluded: set[str],
    target: str, identity: os.stat_result,
) -> None:
    try:
        same = os.path.samestat(home_path(target).stat(), identity)
    except (OSError, ValueError):
        same = False
    if not same:
        # A replacement with the same name has never been prepared.
        raise ResumeRejected("Home 目录已变化")
    state.load()
    preferred = load_default_home(state.path.parent).name
    latest = state.next_home(state.groups.get(group, []), origin, excluded, preferred=preferred)
    if target != latest:
        raise _RouteChanged


def _recheck_rotation_members(
    binary: str, state: RotationState, group: str, order: list[str],
) -> None:
    def in_scope() -> list[str]:
        state.load()
        members = set(state.groups.get(group, []))
        return [name for name in order if name in members and rotation_home_exists(name)]

    pending = pending_rechecks(state, in_scope())
    recheck_expired(binary, state, pending, first_available=True, group=group)
    # A probe can outlive the membership that authorized it. Recheck scope
    # before a second batch, and never use an already rejected peer as proof.
    members = in_scope()
    if members and not any(state.available(name, time.time()) for name in members):
        refresh_rotation_quota(
            binary, state, [name for name in members if name not in pending], group=group,
        )


def run_rotation(real_codex: str, args: list[str], current: str, group: str) -> int:
    window = RotationWindow() if sys.stdin.isatty() and sys.stdout.isatty() else None
    if window is not None:
        window.rotation_group = group

    def stop(signum, _frame):
        raise SystemExit(128 + signum)

    # The foreground TUI now also lives between two _run_session calls.
    # Keep cleanup armed while the target index and credentials are checked.
    handlers = {}
    try:
        if window is not None:
            for sig in (signal.SIGTERM, signal.SIGHUP):
                handlers[sig] = signal.signal(sig, stop)
        return _rotate(real_codex, args, current, group, window)
    finally:
        try:
            if window is not None:
                window.close()
        finally:
            for sig, handler in handlers.items():
                signal.signal(sig, handler)


def _rotate(real_codex, args, current, group, window):
    with ExitStack() as prepared:
        return _rotate_sessions(real_codex, args, current, group, window, prepared)


def _rotate_sessions(real_codex, args, current, group, window, prepared: ExitStack):
    state = RotationState()
    members = state.members(group)
    origin = current
    default = load_default_home(state.path.parent)
    tried: set[str] = set()
    resume_failures: set[str] = set()
    deferred: set[str] = set()
    rechecked: set[str] = set()
    catalog_unconfirmed = False
    trust_source = None
    target = current if state.available(current, time.time()) else state.next_home(members, current, tried)
    if target is not None:
        pending = pending_rechecks(state, members)
        if pending:
            try:
                schedule_expired_recheck(real_codex, state.path.parent, pending, group=group)
            except OSError:
                log_note(home_path(current), "无法启动到期额度复查")
    else:
        _recheck_rotation_members(real_codex, state, group, members)
        members = state.groups.get(group, [])
        if current not in members:
            return _report_exhausted(state, members)
        target = current if state.available(current, time.time()) else state.next_home(members, current, tried)
        if target is None:
            return _report_exhausted(state, members)
    if target != current:
        sync_project_trust(real_codex)
        now = time.time()
        old_status = home_indicator(state, current, now, stream=sys.stderr)
        new_status = home_indicator(state, target, now, stream=sys.stderr)
        print(
            f"[codex-auto] {current} {old_status}，使用 {target} {new_status}。",
            file=sys.stderr,
        )
        trust_source = home_path(current)
        current = target

    failure = None
    source = home_path(current)
    refreshed = False
    resume_goal = None
    interrupted_turn = None
    resume_model = None
    child_report = None
    coordinator = None
    permissions = {}
    verify = None
    replans = 0
    home = source

    def before_handoff():
        verify()
        prepared.close()

    while True:
        tried.add(current)
        if window is not None and window.process is not None and window.process.poll() is not None:
            return _native_status(window.process.returncode)
        started_ns = time.time_ns()
        try:
            if verify is not None:
                verify()
                if window is not None and window.process is not None:
                    log_note(home, f"保留原窗口，准备切换后端 · 会话={resume_goal}")
                else:
                    command = shlex.join(["codex-auto", "--auto-home", current, *args])
                    indicator = home_indicator(state, current, time.time(), stream=sys.stderr)
                    print(
                        f"[codex-auto] 准备切换到 {current} {indicator}。手动续接可用 {command}",
                        file=sys.stderr,
                    )
            code, quota_failure = _run_session(
                real_codex,
                args,
                home,
                resume_goal=resume_goal,
                interrupted_turn=interrupted_turn,
                trust_source=trust_source,
                on_thread_opened=(
                    partial(_save_rotated_home, state.path.parent, default, origin, current, home, group)
                    if trust_source is not None else None
                ),
                resume_model=resume_model,
                before_handoff=before_handoff if verify is not None else None,
                **({"coordinator": coordinator} if coordinator else {}),
                **({"window": window} if window is not None else {}),
                **({"child_report": child_report} if child_report and child_report.text else {}),
                **({"pause": failure.pause} if failure and failure.pause else {}),
            )
        except _RouteChanged:
            tried.discard(current)
            replans += 1
            if replans > 3:
                if window is not None:
                    window.close()
                print("[codex-auto] 轮换目标频繁变化，已暂停自动续接，请手动恢复。", file=sys.stderr)
                return RESUME_FAILED
        except ResumeRejected as error:
            _record_exit_quota(real_codex, state, current, home, started_ns)
            if window is not None and window.process is not None:
                log_note(home, f"重连未能打开原会话 {error}，尝试下一个 Home。")
            else:
                print(f"[codex-auto] {current} 未能打开原会话 {error}，尝试下一个 Home。", file=sys.stderr)
            resume_failures.add(current)
        else:
            if quota_failure is None:
                _record_exit_quota(real_codex, state, current, home, started_ns)
                return code
            # An accepted resume can immediately hit quota again. Keep this chain
            # bounded until we see fresh foreground work on the new connection.
            if quota_failure.progressed:
                tried = {current}
                resume_failures.clear()
                deferred.clear()
                rechecked.clear()
                catalog_unconfirmed = False
                refreshed = False
            replans = 0
            interrupted_turn = quota_failure.interrupted_turn
            failure, source, origin = quota_failure, home, current
            permissions = getattr(failure, "permissions", None)
            child_report = failure.children
            _mark_exhausted(
                state, current, home, failure.until, workspace=failure.workspace,
                quiet=window is not None and window.process is not None,
            )

        assert failure is not None
        policy = load_policy(state.path.parent)
        persistent = failure.effort == "persistent"
        if persistent and (not policy.resume_persistent or failure.sleeping or not interrupted_turn):
            from .recovery_receipts import record

            record(failure.thread_id, "manual")
            if window:
                window.close()
            print(f"[codex-auto] Persistent 已停止自动续接，请核对任务后手动恢复 {failure.thread_id}。",
                  file=sys.stderr)
            return RESUME_FAILED
        sync_preferences(state.path.parent)
        while True:
            # A rejected resume never becomes the origin of this interruption.
            prepared.close()
            state.load()
            members = state.groups.get(group, [])
            if not members:
                if window is not None:
                    window.close()
                print("[codex-auto] 原轮换组已不存在，已停止自动轮换。", file=sys.stderr)
                return EXHAUSTED
            default = load_default_home(state.path.parent)
            target = state.next_home(members, origin, tried, preferred=default.name)
            if target is None and deferred:
                # Only probes that never reached preparation get a second pass.
                # Release no attempt that could have opened or started a turn.
                tried.difference_update(deferred)
                rechecked.update(deferred)
                deferred.clear()
                time.sleep(0.5)
                continue
            if target is None and not refreshed:
                refreshed = True
                order = rotation_order(members, origin, default.name)
                # A quota refresh alone cannot prove the resumed turn made progress.
                # Only untried peers may participate in this interruption's recheck.
                retryable = [name for name in order if name not in tried]
                if retryable:
                    _recheck_rotation_members(real_codex, state, group, retryable)
                continue
            if target is None:
                if window is not None:
                    window.close()
                if resume_failures and catalog_unconfirmed:
                    from .recovery_receipts import record

                    record(failure.thread_id, "unverified")
                    print(f"[codex-auto] 未能恢复，部分 Home 的 Persistent 能力未确认。"
                          f"请核对连接和模型后手动恢复 {failure.thread_id}。", file=sys.stderr)
                    return RESUME_FAILED
                if resume_failures:
                    print("[codex-auto] 可用 Home 均无法恢复该会话。", file=sys.stderr)
                    return RESUME_FAILED
                return _report_exhausted(state, members)
            tried.add(target)
            try:
                destination = home_path(target)
                # Keep the inode alive across slow preparation, even if a user
                # deletes the directory and immediately recreates its name.
                handle = os.open(destination, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW)
                prepared.callback(os.close, handle)
                identity = os.fstat(handle)
            except (OSError, ValueError):
                resume_failures.add(target)
                continue
            verify = partial(_verify_route, state, group, origin, tried - {target}, target, identity)
            resume = None
            coordinator = None
            chosen = None
            if persistent:
                from .resume_catalog import cached_persistent

                support = resume_model_support(
                    real_codex, _child_env(destination), failure.model, "persistent"
                ) if failure.model else Support.INCOMPLETE
                if support is Support.YES:
                    chosen = (failure.model, "persistent")
                elif (support in (Support.TIMEOUT, Support.TRANSPORT)
                      and cached_persistent(destination, failure.model)):
                    log_note(destination, f"Persistent {support.value}，按目标缓存尝试原模式并复核")
                    chosen = (failure.model, "persistent")
                elif (failure.model and support not in (Support.NO, Support.UNVERIFIED)
                      and target not in rechecked):
                    log_note(destination, f"Persistent {support.value}，稍后复查模型目录")
                    deferred.add(target)
                    continue
                elif not policy.allow_downgrade or support is Support.UNVERIFIED:
                    catalog_unconfirmed |= support is not Support.NO
                    log_note(destination, f"Persistent {support.value}，跳过")
                    resume_failures.add(target)
                    continue
                else:
                    log_note(destination, f"Persistent {support.value}，按已启用的降级策略尝试恢复")
            if interrupted_turn:
                coordinator = ResumeCoordinator(
                    failure.thread_id, interrupted_turn, failure.model,
                    replace(policy, allow_downgrade=False) if chosen else policy,
                    sleeping=failure.sleeping, root=failure.root_turn_id,
                    cwd=failure.cwd, permissions=permissions, ordinary=not persistent,
                )
            try:
                resume = _resume_args(failure, source, destination)
                if resume and source != destination and child_report is None and policy.review_children:
                    # The TUI may have already exited. Never infer liveness from disk.
                    child_report = review_now(source, failure.thread_id, None, None)
                ready = resume is not None and _prepare_resume(
                    real_codex, destination, failure, strict=True,
                )
            except _MaintenanceBusy as exc:
                if window is not None:
                    window.close()
                print(f"[codex-auto] {exc}，暂停轮换。结束后请运行 codex resume {failure.thread_id}。",
                      file=sys.stderr)
                return os.EX_TEMPFAIL
            except (OSError, ValueError):
                ready = False
            if resume is None or not ready:
                log_note(destination, "跳过轮换目标 · 原会话不可恢复")
                if window is None or window.process is None:
                    print(
                        f"[codex-auto] {target} 无法恢复共享会话 {failure.thread_id}，跳过。",
                        file=sys.stderr,
                    )
                resume_failures.add(target)
                continue
            live = window is not None and window.process is not None
            resume_model = chosen
            if not persistent and policy.preserve_model:
                resume_model = _compatible_model(
                    real_codex, destination, failure.model, failure.effort,
                    **({"quiet": True} if live else {}),
                )
            trust_source = source
            resume_goal = failure.thread_id
            current, home, args = target, destination, resume
            break


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["dedup-installs"]:
        return run_dedup(args[1:])
    if args[:1] == ["session-sync"]:
        from .sync_settings import cli

        return cli(args[1:])
    if args[:1] == ["config-sync"]:
        from .config_sync_cli import run_config_sync

        return run_config_sync(args[1:])
    prune_auto_log()
    if args[:1] == ["show"]:
        return run_show(args[1:])
    if args[:1] == ["list"]:
        return run_list(args[1:])
    if args[:1] == ["quota"]:
        return run_quota(args[1:])
    home = home_path(DEFAULT_HOME)
    try:
        if args in (["--help"], ["-h"]):
            print_help()
            return 0
        if args == ["--auto-codex-help"]:
            args = ["--help"]
        try:
            cfg, codex_args, show_help = parse_wrapper_args(args)
            home = home_path(cfg["home"]) if "home" in cfg else active_home(load_settings())
        except (OSError, ValueError) as error:
            if args in (["--auto-config"], ["-ac"]):
                return run_config(home, initial_notice=f"无法载入所选 Home · {error}")
            raise
        if args == ["use"]:
            return run_home_picker(home)
        if args == ["home-path"]:
            print(home)
            return 0
        if args in (["--auto-config"], ["-ac"]):
            return run_config(home)
        if args in (["--watch"], ["-w"]):
            return run_watch(home)
        if show_help:
            print_help()
            return 0
        real_codex = resolve_real_codex(cfg["codex_bin"])
        codex_args = normalize_resume_args(codex_args)
        if should_wrap(codex_args):
            state = RotationState()
            current = next((name for name in list_homes() if home_path(name) == home), None)
            if current is not None:
                sync_preferences(state.path.parent)
            explicit_home = "home" in cfg or bool(os.environ.get("CODEX_HOME"))
            if cfg["account_switch"] and not explicit_home:
                group = cfg["home_group"] if cfg["home_group"] is not None else state.selected
                members = state.members(group or None)
                blocker = rotation_blocker(home, True, members)
                if group and blocker is None and current is not None:
                    return run_rotation(real_codex, codex_args, current, group)
                print(f"[codex-auto] 自动轮换未启用（{blocker}）。", file=sys.stderr)
            if current is not None and not any(os.environ.get(key) for key in ROTATION_OVERRIDES):
                return _run_observed_native(real_codex, codex_args, state, current, home)
        os.execve(real_codex, [real_codex, *codex_args], _child_env(home))
    except (OSError, ValueError) as error:
        log_note(home, f"运行失败 type={type(error).__name__}")
        print(f"[codex-auto] {error}", file=sys.stderr)
        return 127 if isinstance(error, FileNotFoundError) else 2
