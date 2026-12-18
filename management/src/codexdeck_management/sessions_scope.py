"""Home discovery, maintenance locks and shared directory boundaries."""

from __future__ import annotations

import os
from pathlib import Path


def scan_codex_processes(codex_home: Path, proc_root: Path = Path("/proc")) -> list[tuple[int, str]]:
    """Find running codex / app-server processes owned by current user targeting codex_home."""
    return scan_codex_homes([codex_home], proc_root)[codex_home]


def scan_codex_homes(homes, proc_root: Path = Path("/proc")):
    """One fresh process snapshot per idle check, never reused across phases."""
    uid = os.getuid()
    self_pid = os.getpid()
    default_home = (Path.home() / ".codex").resolve()
    found = {home: [] for home in homes}
    targets = {home.resolve(): home for home in found}
    if not targets:
        return found
    if not proc_root.is_dir():
        raise RuntimeError("无法读取本机进程视图，停止维护。")
    native = {"codex", "Codex", "ChatGPT", "codex-code-mode-host"}

    def ambiguous(pid: int):
        for rows in found.values():
            rows.append((pid, "Codex 进程的 Home 无法确认"))

    for entry in proc_root.iterdir():
        if not entry.name.isdecimal() or int(entry.name) == self_pid:
            continue
        pid = int(entry.name)
        comm = ""
        try:
            comm = (entry / "comm").read_text(errors="replace").strip()
            status = (entry / "status").read_text(errors="replace")
            uid_line = next(line for line in status.splitlines() if line.startswith("Uid:"))
            if int(uid_line.split()[1]) != uid:
                continue
            if any(line.startswith("State:") and line.split()[1] == "Z" for line in status.splitlines()):
                continue
            cmdline = [os.fsdecode(part) for part in
                       (entry / "cmdline").read_bytes().split(b"\0") if part]
            try:
                exe_name = Path(os.readlink(entry / "exe").removesuffix(" (deleted)")).name
            except OSError:
                exe_name = comm
        except (FileNotFoundError, ProcessLookupError):
            continue
        except (OSError, ValueError, StopIteration, IndexError):
            if comm in native:
                ambiguous(pid)
            continue
        wrapper = (exe_name in {"node", "nodejs"} and len(cmdline) > 1
                   and Path(cmdline[1]).name in {"codex", "codex.js"})
        if comm not in native and exe_name not in native and not wrapper:
            continue

        try:
            env = (entry / "environ").read_bytes().split(b"\0")
            values = [os.fsdecode(token.partition(b"=")[2]) for token in env
                      if token.startswith(b"CODEX_HOME=")]
            if len(values) > 1:
                ambiguous(pid)
                continue
            raw = values[0] if values else ""
            home = Path(raw).expanduser() if raw else default_home
            if not home.is_absolute():
                home = (entry / "cwd").resolve(strict=True) / home
            target = targets.get(home.resolve())
        except (FileNotFoundError, ProcessLookupError):
            if entry.exists():
                ambiguous(pid)
            continue
        except (OSError, RuntimeError, ValueError):
            ambiguous(pid)
            continue
        if target is not None:
            found[target].append((pid, " ".join(cmdline[:4]) or comm))

    return {home: sorted(rows) for home, rows in found.items()}


def session_roots(home: Path) -> set[Path]:
    return {(home / name).resolve() for name in ("sessions", "archived_sessions")}
