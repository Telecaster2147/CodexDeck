#!/usr/bin/env python3
"""Preview/stop only recognised local managed Codex daemons. No credentials read."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import select
import signal
import sys
import time
from contextlib import suppress
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .clean_connections import daemon_connection_issue, private_auto_socket

CLIENT_NAMES = {"codex", "Codex", "ChatGPT"}


@dataclass(frozen=True)
class Process:
    pid: int
    ppid: int
    uid: int
    start: int
    comm: str
    exe: str
    argv: tuple[str, ...]
    state: str = "S"

    @property
    def identity(self):
        return self.pid, self.start, self.uid, self.exe, self.argv


def read_process(pid: int, proc: Path = Path("/proc")) -> Process:
    directory = proc / str(pid)
    before = (directory / "stat").read_text()
    # comm can contain spaces and parentheses. Split AFTER its closing delimiter.
    fields = before[before.rfind(")") + 2:].split()
    uid_fields = next(line.split()[1:] for line in
                      (directory / "status").read_text().splitlines()
                      if line.startswith("Uid:"))
    ids = [int(value) for value in uid_fields]
    if len(ids) != 4:
        raise ValueError("incomplete process UID metadata")
    owned = all(value == os.getuid() for value in ids)
    # Preserve cross-user parent links, e.g. root-owned WSL/login ancestors.
    # Foreign/mixed-credential processes carry uid=-1 and no executable/argv;
    # they participate in ancestry only and never become cleanup targets.
    argv = (tuple(os.fsdecode(part) for part in
                  (directory / "cmdline").read_bytes().split(b"\0") if part)
            if owned else ())
    state = fields[0]
    exe = "" if state == "Z" or not owned else os.readlink(directory / "exe")
    after = (directory / "stat").read_text()
    latter = after[after.rfind(")") + 2:].split()
    if fields[19] != latter[19] or fields[1] != latter[1]:
        raise ProcessLookupError("process changed during inspection")
    return Process(pid, int(fields[1]), ids[0] if owned else -1, int(fields[19]),
                   (directory / "comm").read_text().strip(), exe, argv, state)


def read_parent_metadata(pid: int, proc: Path = Path("/proc")) -> Process:
    """Ancestry-only fallback; stat alone grants no eligibility for signalling."""
    text = (proc / str(pid) / "stat").read_text()
    close = text.rfind(")")
    fields = text[close + 2:].split()
    return Process(pid, int(fields[1]), -1, int(fields[19]),
                   text[text.find("(") + 1:close], "", (), fields[0])


def snapshot(proc: Path = Path("/proc")) -> dict[int, Process]:
    result = {}
    for path in proc.iterdir():
        if not path.name.isdecimal():
            continue
        try:
            item = read_process(int(path.name), proc)
            result[item.pid] = item
        except (FileNotFoundError, ProcessLookupError):
            continue
        except (OSError, ValueError, StopIteration, IndexError):
            # A relevant opaque process means we lack a reliable client check.
            try:
                comm = (path / "comm").read_text().strip()
            except OSError:
                continue
            if comm in CLIENT_NAMES or comm.startswith("codex-code-mode"):
                raise RuntimeError(f"PID {path.name} 信息读取不完整，停止清理。")
            try:
                item = read_parent_metadata(int(path.name), proc)
                result[item.pid] = item
            except (OSError, ValueError, IndexError):
                continue
    return result


def ancestors(processes: dict[int, Process], self_pid: int,
              *, strict: bool = True) -> set[int]:
    if self_pid not in processes:
        raise RuntimeError("进程视图缺少待保护进程，停止清理。")
    protected = {self_pid}
    current = processes.get(self_pid)
    while current is not None and current.ppid > 0:
        if current.ppid in protected:
            if strict:
                raise RuntimeError("进程父子关系出现循环，停止清理。")
            break
        protected.add(current.ppid)
        parent_pid = current.ppid
        current = processes.get(parent_pid)
        if current is None and parent_pid != 1 and strict:
            raise RuntimeError(f"祖先链信息不完整：父进程 PID {parent_pid} 缺失；"
                               "可能已退出或受 /proc 可见范围限制。本轮未发送信号。")
    return protected


def executable_path(item: Process) -> Path:
    # Linux decorates /proc/PID/exe after an upgrade or hard-link replacement.
    # Keep the raw link in Process.identity for the final pidfd recheck.
    return Path(item.exe.removesuffix(" (deleted)"))


def package_location(item: Process) -> tuple[Path, str] | None:
    parts = executable_path(item).parts
    if (len(parts) >= 6 and parts[-6:-3] == ("packages", "app-server-daemon", "releases")
            and parts[-2] == "bin" and parts[-1] in {"codex", "codex-code-mode-host"}):
        return Path(*parts[:-6]), parts[-1]
    return None


def targets(processes: dict[int, Process], home: Path) -> dict[int, str]:
    return all_targets(processes, (home,))


def cleanup_homes(explicit: Path | None) -> tuple[Path, ...]:
    if explicit is not None:
        return (explicit.expanduser().resolve(),)
    homes = {(Path.home() / ".codex").resolve()}
    root = Path.home() / ".multicodex"
    if root.is_dir() and not root.is_symlink():
        homes.update(
            path.resolve() for path in root.iterdir()
            if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}", path.name)
            and path.is_dir() and not path.is_symlink()
        )
    from .sessions import registered_homes

    homes.update(registered_homes())
    if override := os.environ.get("CODEX_HOME"):
        homes.add(Path(override).expanduser().resolve())
    return tuple(sorted(homes))


def all_targets(processes: dict[int, Process], homes: tuple[Path, ...]) -> dict[int, str]:
    primary = (Path.home() / ".codex").resolve()
    selected: dict[Path, dict[int, str]] = {home: {} for home in homes}
    helpers = []
    uid = os.getuid()
    for item in processes.values():
        if item.uid != uid or item.state == "Z" or (location := package_location(item)) is None:
            continue
        package_home, binary = location
        if package_home != primary and package_home not in selected:
            continue
        args = item.argv[1:]
        if binary == "codex":
            if args[:1] != ("app-server",):
                continue
            if "--managed-daemon" in args:
                label = "managed app-server"
            elif args == ("app-server", "daemon", "pid-update-loop"):
                label = "daemon pid-update-loop"
            else:
                continue
        identity = process_home(item)
        if identity not in selected or package_home not in (identity, primary):
            continue
        if binary == "codex":
            selected[identity][item.pid] = label
        else:
            helpers.append((identity, item))
    roots = {home: set(items) for home, items in selected.items()}
    for home, item in helpers:
        if item.ppid == 1 or roots[home].intersection(ancestors(processes, item.pid, strict=False)):
            selected[home][item.pid] = "daemon code-mode-host"
    return {pid: label for home in homes for pid, label in selected[home].items()}


def process_home(item: Process, proc: Path = Path("/proc")) -> Path | None:
    """Resolve the Home of a process whose identity has been rechecked."""
    try:
        directory = proc / str(item.pid)
        raw = (directory / "environ").read_bytes().split(b"\0")
        values = [os.fsdecode(value.partition(b"=")[2])
                  for value in raw if value.startswith(b"CODEX_HOME=")]
        if len(values) > 1:
            return None
        if values and values[0]:
            path = Path(values[0])
            if not path.is_absolute():
                cwd = (directory / "cwd").readlink()
                if not cwd.is_absolute() or str(cwd).endswith(" (deleted)"):
                    return None
                path = cwd / path
        else:
            path = Path.home() / ".codex"
        resolved = path.resolve()
        if read_process(item.pid, proc).identity == item.identity:
            return resolved
    except (OSError, RuntimeError, ValueError, IndexError, StopIteration):
        pass
    return None


def isolated_client(item: Process, homes: tuple[Path, ...], target_family: set[int]) -> bool:
    # A live client with an unverified Home or a daemon ancestor still blocks.
    if target_family:
        return False
    args = item.argv[1:]
    remote = [arg.removeprefix("--remote=") if arg.startswith("--remote=")
              else next(iter(args[index + 1:index + 2]), "")
              for index, arg in enumerate(args) if arg == "--remote" or arg.startswith("--remote=")]
    if args[:2] == ("app-server", "proxy") or (
        remote and (len(remote) != 1 or not private_auto_socket(item.pid, item.ppid, remote[0]))
    ):
        return False
    identity = process_home(item)
    return identity is not None and identity not in homes


def unrecognized(item: Process) -> str | None:
    args = item.argv[1:]
    if (args[:3] == ("app-server", "daemon", "pid-update-loop")
            or (args[:1] == ("app-server",) and "--managed-daemon" in args)):
        return "后台服务的程序路径或 Home 无法按受管规则验证"
    if item.comm.startswith("codex-code-mode") or executable_path(item).name == "codex-code-mode-host":
        return "助手进程的程序路径、Home 或服务归属无法验证"
    return None


def blockers(processes: dict[int, Process], chosen: dict[int, str],
             self_pid: int, homes: tuple[Path, ...]) -> list[tuple[int, str]]:
    result = []
    for pid in sorted(ancestors(processes, self_pid).intersection(chosen)):
        result.append((pid, "工具自身或其祖先进程，整轮停止"))
    for item in processes.values():
        if item.pid == self_pid or item.uid != os.getuid() or item.state == "Z":
            continue
        native = item.comm in CLIENT_NAMES or executable_path(item).name in CLIENT_NAMES
        wrapper = (executable_path(item).name in {"node", "nodejs"}
                   and len(item.argv) > 1
                   and Path(item.argv[1]).name in {"codex", "codex.js"})
        reason = unrecognized(item) if native or item.comm.startswith("codex-code-mode") or (
            executable_path(item).name == "codex-code-mode-host"
        ) else None
        if item.pid not in chosen and (native or wrapper or reason):
            family = set(chosen).intersection(ancestors(processes, item.pid, strict=False))
            if not isolated_client(item, homes, family):
                result.append((item.pid, reason or "目标 Home 有活跃客户端，或无法确认客户端的 Home"))
    for pid, label in chosen.items():
        if label == "managed app-server" and (issue := daemon_connection_issue(pid)):
            result.append((pid, issue))
    return sorted(set(result))


def pidfd_api():
    """Use the libc wrappers on Linux Python builds missing the optional bindings."""
    if hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal"):
        return os.pidfd_open, signal.pidfd_send_signal
    import ctypes

    try:
        libc = ctypes.CDLL(None, use_errno=True)
        open_fd = libc.pidfd_open
        send_fd = libc.pidfd_send_signal
    except (OSError, AttributeError) as exc:
        raise RuntimeError("Python 与 libc 均缺少 pidfd 接口，仅支持预览。") from exc
    open_fd.argtypes = [ctypes.c_int, ctypes.c_uint]
    send_fd.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint]

    def checked(result):
        if result < 0:
            number = ctypes.get_errno()
            raise OSError(number, os.strerror(number))
        return result

    def acquire(pid):
        return checked(open_fd(pid, 0))

    def send(fd, sig):
        checked(send_fd(fd, sig, None, 0))

    return acquire, send


def ready(fd: int) -> bool:
    poller = select.poll()
    poller.register(fd, select.POLLIN)
    return bool(poller.poll(0))


class CleanupProtected(RuntimeError):
    def __init__(self, message: str, issues: list[tuple[int, str]] | None = None):
        super().__init__(message)
        self.issues = issues or []


@dataclass
class ProcessOutcome:
    status: str = "not_executed"
    signals: list[str] = field(default_factory=list)


def recheck(
    original: Process, homes: tuple[Path, ...], self_pid: int,
    approved: dict[int, Process] | None = None, sent=None,
) -> None:
    # /proc/PID/environ can disappear between snapshot and Home lookup on
    # exit. Only retry for an already signalled, pidfd-anchored identity.
    deadline = time.monotonic() + 1.0
    while True:
        current = snapshot()
        chosen = all_targets(current, homes)
        issues = blockers(current, chosen, self_pid, homes)
        if not issues:
            break
        if not sent or time.monotonic() >= deadline or any(
            pid not in sent or approved is None or pid not in approved
            or current[pid].identity != approved[pid].identity for pid, _ in issues
        ):
            details = "、".join(f"PID {pid} {note}" for pid, note in issues)
            raise CleanupProtected(f"检测到客户端或受保护进程，停止后续信号发送。{details}", issues)
        time.sleep(0.04)
    if approved is not None and any(
        pid not in approved or current[pid].identity != approved[pid].identity for pid in chosen
    ):
        raise RuntimeError("清理进程身份或范围已变化，停止后续信号发送。")
    fresh = current.get(original.pid)
    if fresh is None or fresh.state == "Z":
        raise ProcessLookupError("目标已退出，跳过。")
    if fresh.identity != original.identity or fresh.pid not in chosen:
        raise CleanupProtected("目标身份或资格已变化，停止后续信号发送。")


def stop(processes: dict[int, Process], chosen: dict[int, str],
         homes: tuple[Path, ...], self_pid: int, timeout: float, force: bool,
         *, report=print, outcomes: dict[int, ProcessOutcome] | None = None) -> int:
    if outcomes is None:
        outcomes = {}
    outcomes.update((pid, ProcessOutcome()) for pid in chosen)
    handles = {}
    sent = set()
    approved = {pid: processes[pid] for pid in chosen}
    active: int | None = None

    def signal_targets(sig: signal.Signals) -> None:
        nonlocal active
        for pid, fd in handles.items():
            active = pid
            try:
                if ready(fd):
                    outcomes[pid].status = "exited"
                    continue
                recheck(processes[pid], homes, self_pid, approved, sent)
                send(fd, sig)
            except (FileNotFoundError, ProcessLookupError):
                outcomes[pid].status = "exited"
                continue
            sent.add(pid)
            label = sig.name.removeprefix("SIG")
            outcomes[pid].signals.append(label)
            outcomes[pid].status = "sent"
            report(f"{label}  {pid}  {chosen[pid]}")
        active = None

    try:
        if issues := blockers(processes, chosen, self_pid, homes):
            raise CleanupProtected("存在受保护进程或 CLI；本轮未发送信号。", issues)
        acquire, send = pidfd_api()
        # Anchor process identity with pidfds before sending ANY signal.
        # Stop the update loop before the server it can relaunch. Stop helpers
        # while their parent is still identifiable.
        order = {"daemon pid-update-loop": 0, "daemon code-mode-host": 1}
        for pid in sorted(chosen, key=lambda pid: order.get(chosen[pid], 2)):
            active = pid
            try:
                fd = acquire(pid)
            except ProcessLookupError:
                outcomes[pid].status = "exited"
                continue
            handles[pid] = fd
            try:
                fresh = read_process(pid)
            except (FileNotFoundError, ProcessLookupError):
                os.close(handles.pop(pid))
                outcomes[pid].status = "exited"
                continue
            if fresh.identity != processes[pid].identity:
                raise RuntimeError(f"PID {pid} 身份改变，本轮未发送信号。")
        # pidfd signalling never follows a reused numeric PID or process group.
        signal_targets(signal.SIGTERM)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and any(not ready(fd) for fd in handles.values()):
            time.sleep(0.1)
        if force:
            signal_targets(signal.SIGKILL)
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline and any(not ready(fd) for fd in handles.values()):
                time.sleep(0.1)
        remaining = [pid for pid, fd in handles.items() if not ready(fd)]
        after = snapshot()
        new_targets = all_targets(after, homes)
        still_blocked = blockers(after, new_targets, self_pid, homes)
        for pid in remaining:
            outcomes[pid].status = "timed_out"
        for pid, _ in still_blocked:
            outcomes.setdefault(pid, ProcessOutcome()).status = "protected"
        if remaining or new_targets or still_blocked:
            report("仍有相关进程或新进程出现；请关闭自动拉起它们的客户端后重试。")
            report(f"剩余 PID：{sorted(set(remaining) | set(new_targets) | {pid for pid, _ in still_blocked})}")
            return 2
        report("本轮目标均已退出。")
        return 0
    except CleanupProtected as exc:
        if active is not None:
            outcomes[active].status = "protected"
        for pid, _ in exc.issues:
            outcomes.setdefault(pid, ProcessOutcome()).status = "protected"
        report(f"停止：{exc}")
        return 2
    except (RuntimeError, OSError) as exc:
        if active is not None:
            outcomes[active].status = "failed"
        report(f"停止：{exc}")
        return 2
    except KeyboardInterrupt:
        report("已中断；已发送的信号不撤回。")
        return 130
    finally:
        for pid, fd in handles.items():
            with suppress(OSError):
                if ready(fd):
                    outcomes[pid].status = "exited"
            os.close(fd)


@dataclass(frozen=True)
class CleanupPlan:
    homes: tuple[Path, ...]
    processes: dict[int, Process]
    selected: dict[int, str]
    issues: list[tuple[int, str]]
    details: dict
    signature: str


def inspect_cleanup(homes: tuple[Path, ...], *, self_pid: int | None = None) -> CleanupPlan:
    if os.getuid() == 0:
        raise RuntimeError("请使用普通用户运行，勿使用 sudo/root。")
    if self_pid is None:
        self_pid = os.getpid()
    processes = snapshot()
    chosen = all_targets(processes, homes)
    issues = blockers(processes, chosen, self_pid, homes)

    def row(pid: int, note: str) -> dict:
        item = processes[pid]
        home = process_home(item)
        return {"pid": pid, "ppid": item.ppid, "start": item.start,
                "home": str(home) if home is not None else None, "client": item.comm,
                "reason": note}

    roots = []
    for home in homes:
        try:
            info = home.stat()
            roots.append((str(home.resolve()), info.st_dev, info.st_ino))
        except FileNotFoundError:
            roots.append((str(home), None, None))
    details = {"homes": [str(home) for home in homes],
               "targets": [row(pid, reason) for pid, reason in sorted(chosen.items())],
               "blockers": [row(pid, reason) for pid, reason in issues]}
    identities = [processes[pid].identity for pid in sorted(set(chosen) | dict(issues).keys())]
    signature = hashlib.sha256(json.dumps([roots, identities, details], sort_keys=True).encode()).hexdigest()
    return CleanupPlan(homes, processes, chosen, issues, details, signature)


def execute_cleanup(plan: CleanupPlan, *, timeout: float = 5, force: bool = False,
                    report=print, outcomes: dict[int, ProcessOutcome] | None = None) -> int:
    if plan.issues:
        if outcomes is not None:
            outcomes.update((pid, ProcessOutcome()) for pid in plan.selected)
            outcomes.update((pid, ProcessOutcome("protected")) for pid, _ in plan.issues)
        report("存在受保护进程或 CLI；本轮未发送信号。")
        return 2
    if not plan.selected:
        report("未发现符合规则的受管 daemon。")
        return 0
    return stop(plan.processes, plan.selected, plan.homes, os.getpid(), timeout, force,
                report=report, outcomes=outcomes)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="codex-clean",
        description="清理当前用户的受管 Codex daemon；默认只预览。",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("-e", "--execute", action="store_true", help="确认所有客户端已退出后，发送 SIGTERM")
    mode.add_argument("--dry-run", action="store_true", help="仅预览（默认）")
    parser.add_argument("-f", "--force", action="store_true", help="配合 -e/--execute，等待超时后对原目标发 SIGKILL")
    parser.add_argument("--timeout", type=float, default=5, help="TERM 等待秒数，默认 5，范围 1–60")
    parser.add_argument("--home", type=Path,
                        help="只清理指定 Home；默认覆盖 ~/.codex、~/.multicodex 下所有 Home 和显式 CODEX_HOME")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--expect", help="只执行与此预览身份相同的目标")
    args = parser.parse_args(argv)
    if args.expect and not args.execute:
        parser.error("--expect 需配合 --execute")
    if args.force and not args.execute:
        parser.error("--force 需配合 --execute")
    if not 1 <= args.timeout <= 60:
        parser.error("--timeout 应在 1–60 秒之间")
    try:
        if args.execute:
            from .sessions import session_changes
            from .sessions_guards import quota_exclusion

            with session_changes(), quota_exclusion():
                plan = inspect_cleanup(cleanup_homes(args.home))
                if args.expect and args.expect != plan.signature:
                    raise RuntimeError("清理目标或保护范围已变化，请重新预览。")
                lines = []
                outcomes: dict[int, ProcessOutcome] = {}
                status = execute_cleanup(plan, timeout=args.timeout, force=args.force,
                                         report=lines.append if args.json else print, outcomes=outcomes)
                if args.json:
                    print(json.dumps({**plan.details, "mode": "execute", "status": status,
                                      "messages": lines,
                                      "outcomes": {pid: asdict(row) for pid, row in sorted(outcomes.items())}},
                                     ensure_ascii=False))
                return status
        plan = inspect_cleanup(cleanup_homes(args.home))
        if args.json:
            print(json.dumps({**plan.details, "mode": "dry-run", "signature": plan.signature},
                             ensure_ascii=False))
            return 2 if plan.issues else 0
        print("模式：预览（零信号）")
        print("目标目录：", "、".join(map(str, plan.homes)))
        for item in plan.details["targets"]:
            print(f"候选  {item['pid']:<8} PPID={item['ppid']:<8} {item['reason']} · {item['home']}")
        for item in plan.details["blockers"]:
            print(f"保护  {item['pid']:<8} {item['reason']} · {item['home'] or 'Home 未知'}")
        if plan.issues:
            print("请退出目标 Home 的 Codex 客户端后重试。本轮未发送信号。")
            return 2
        if not plan.selected:
            print("未发现符合规则的受管 daemon。")
            return 0
        print("后台 daemon 也可能正在服务桌面/远端客户端；执行前请确认它们已退出。")
        print("仅预览；确认后使用 codex-clean --execute。")
        return 0
    except (OSError, RuntimeError) as exc:
        print(f"停止：{exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("已中断；已发送的信号不撤回。", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
