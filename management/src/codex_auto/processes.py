"""Processes support for codex-auto."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import termios
import time
from pathlib import Path
from typing import Any

from .constants import ANSI_TERMINAL_MODES_RESET, ANSI_TERMINAL_RESET


def _descendant_pids(root_pid: int, proc_root: Path = Path("/proc")) -> list[int]:
    """Return [root_pid, ...descendants] owned by current UID."""
    uid = os.getuid()
    children_of: dict[int, list[int]] = {}
    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return [root_pid]

    for entry in entries:
        if not entry.name.isdecimal():
            continue
        pid = int(entry.name)
        try:
            st_text = (entry / "status").read_text(errors="replace")
            uid_line = next(line for line in st_text.splitlines() if line.startswith("Uid:"))
            if int(uid_line.split()[1]) != uid:
                continue
            stat_txt = (entry / "stat").read_text(errors="replace")
            after = stat_txt[stat_txt.rfind(")") + 2 :].split()
            ppid = int(after[1])
            children_of.setdefault(ppid, []).append(pid)
        except (OSError, StopIteration, ValueError, IndexError):
            continue

    result: list[int] = []
    seen: set[int] = set()
    stack = [root_pid]
    while stack:
        cur = stack.pop(0)
        if cur in seen:
            continue
        seen.add(cur)
        result.append(cur)
        for ch in children_of.get(cur, ()):
            if ch not in seen:
                stack.append(ch)
    return result


def codex_home_in_use(
    home: Path, proc_root: Path = Path("/proc"), *, frontend_only: bool = False
) -> int | None:
    """Find a live Codex frontend or daemon using this data directory."""
    for entry in proc_root.iterdir():
        if not entry.name.isdecimal():
            continue
        try:
            if entry.stat().st_uid != os.getuid():
                continue
            command = (entry / "comm").read_text().strip()
            known_command = command.lower() in {"codex", "chatgpt"} or command.startswith(
                "codex-code-mode"
            )
            args = (entry / "cmdline").read_bytes().split(b"\0")
            names = {Path(os.fsdecode(arg)).name for arg in args[:2] if arg}
            if not known_command and not names.intersection({"codex", "codex.js"}):
                continue
            if not any(args):
                continue
            if frontend_only and (
                b"app-server" in args[1:3] or command.startswith("codex-code-mode")
            ):
                continue
            env = (entry / "environ").read_bytes().split(b"\0")
            raw_home = next(
                (
                    os.fsdecode(item.partition(b"=")[2])
                    for item in env
                    if item.startswith(b"CODEX_HOME=")
                ),
                "",
            )
            path = Path(raw_home).expanduser() if raw_home else Path.home() / ".codex"
            if not path.is_absolute():
                path = (entry / "cwd").resolve() / path
            if path.resolve() == home:
                return int(entry.name)
        except (FileNotFoundError, ProcessLookupError):
            continue
        except PermissionError:
            if command_is_codex(entry):
                raise ValueError(f"无法确认 Codex 进程 {entry.name} 使用的 Home") from None
    return None


def command_is_codex(entry: Path) -> bool:
    try:
        command = (entry / "comm").read_text().strip().lower()
    except (FileNotFoundError, ProcessLookupError):
        return False
    return command in {"codex", "chatgpt", "node", "nodejs"} or command.startswith(
        "codex-code-mode"
    )


def restore_terminal(orig_termios: list[Any] | None, *, leave_alt_screen: bool = True) -> None:
    """Restore saved termios settings and exit TUI modes cleanly without moving cursor on normal exit."""
    if orig_termios is not None and sys.stdin.isatty():
        try:
            termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, orig_termios)
        except termios.error:
            pass
    if sys.stdout.isatty():
        try:
            # Avoid sending \x1b[?1049l on normal exit: Codex already exited alt-screen and printed
            # its exit summary, so a second ?1049l triggers DECRC and jumps the cursor back up.
            sys.stdout.write(ANSI_TERMINAL_RESET if leave_alt_screen else ANSI_TERMINAL_MODES_RESET)
            sys.stdout.flush()
        except OSError:
            pass


def _process_identity(pid: int) -> tuple[int, int] | None:
    """Return the PID and Linux start time, excluding zombies and other users."""
    try:
        path = Path("/proc") / str(pid)
        status = (path / "status").read_text()
        uid = next(line for line in status.splitlines() if line.startswith("Uid:"))
        if int(uid.split()[1]) != os.getuid():
            return None
        stat = (path / "stat").read_text()
        fields = stat[stat.rfind(")") + 2 :].split()
        if fields[0] == "Z":
            return None
        return pid, int(fields[19])
    except (OSError, StopIteration, ValueError, IndexError):
        return None


def _signal_identity(identity: tuple[int, int], sig: int) -> None:
    pid, _ = identity
    if _process_identity(pid) == identity:
        try:
            os.kill(pid, sig)
        except OSError:
            pass


def terminate_process_tree(proc: subprocess.Popen[Any], stop_timeout: float) -> None:
    """Stop tracked descendants even when the parent exits before they do."""
    root = _process_identity(proc.pid)
    if root is None:
        return
    tracked: set[tuple[int, int]] = {root}
    signalled: set[tuple[int, int]] = set()
    deadline = time.monotonic() + max(0.0, stop_timeout)
    while True:
        if _process_identity(proc.pid) == root:
            for pid in _descendant_pids(proc.pid):
                identity = _process_identity(pid)
                if identity is not None:
                    tracked.add(identity)
        # Descendants first; the parent shares the caller's foreground process group.
        for identity in sorted(tracked - signalled, key=lambda item: item == root):
            _signal_identity(identity, signal.SIGTERM)
            signalled.add(identity)
        alive = {identity for identity in tracked if _process_identity(identity[0]) == identity}
        if not alive or time.monotonic() >= deadline:
            break
        time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
    for identity in alive:
        _signal_identity(identity, signal.SIGKILL)
    try:
        proc.wait(timeout=3.0)
    except subprocess.TimeoutExpired:
        pass
