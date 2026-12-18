"""Home discovery, maintenance locks and shared directory boundaries."""

from __future__ import annotations

import fcntl
import json
import os
import re
import stat as stat_mode
import tempfile
import tomllib
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from codexdeck.xdg import state_home

from .sessions_store import local_state_db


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


def related_homes(home: Path) -> list[Path]:
    homes = [home]
    roots = session_roots(home)
    selected = selected_codex_home().resolve()
    known = set(managed_session_homes())
    if selected.is_dir():
        known.add(selected)
    remaining = {item: session_roots(item) for item in sorted(known - {home})}
    while peers := [item for item, paths in remaining.items() if roots & paths]:
        for item in peers:
            homes.append(item)
            roots.update(remaining.pop(item))
    return homes


def prune_scopes(home: Path) -> list[Path]:
    """Pick one indexed Home per independent library, with the current Home first."""
    seen: set[Path] = set()
    scopes = []
    for candidate in dict.fromkeys([home, *managed_session_homes()]):
        if candidate in seen:
            continue
        peers = related_homes(candidate)
        seen.update(peers)
        if indexed := next((peer for peer in peers if local_state_db(peer) is not None), None):
            scopes.append(indexed)
    return scopes


def check_local_databases(home: Path) -> None:
    config = home / "config.toml"
    if os.environ.get("CODEX_SQLITE_HOME") or (
        config.is_file() and "sqlite_home" in tomllib.loads(config.read_text(encoding="utf-8"))
    ):
        raise ValueError(f"请取消 SQLite 路径覆盖后操作：{home}")
    paths = [*home.glob("state_*.sqlite*"), *home.glob("thread_history_*.sqlite*"),
             *home.glob("goals_*.sqlite*"), home / "session_index.jsonl"]
    for path in paths:
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if not stat_mode.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError(f"索引和数据库必须是各 Home 的独立本地文件：{path}")


def atomic_json(path: Path, value: Any) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as stream:
        staged = Path(stream.name)
        try:
            json.dump(value, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
            staged.replace(path)
        finally:
            staged.unlink(missing_ok=True)


SHARED_SESSION_DIRS = ("sessions", "archived_sessions")


def linked_home_registry() -> Path:
    return state_home() / "codex-sessions" / "linked-homes.json"


def registered_homes() -> set[Path]:
    try:
        values = json.loads(linked_home_registry().read_text())
    except FileNotFoundError:
        return set()
    if not isinstance(values, list) or any(not isinstance(path, str) or not Path(path).is_absolute()
                                           for path in values):
        raise ValueError("共享 Home 记录无效")
    return {Path(path) for path in values if Path(path).is_dir() and not Path(path).is_symlink()}


def managed_session_homes() -> list[Path]:
    default = (Path.home() / ".codex").resolve()
    root = Path.home() / ".multicodex"
    if root.is_symlink():
        raise ValueError("~/.multicodex 必须是实际目录")
    children = (
        sorted(path.resolve() for path in root.iterdir()
               if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}", path.name)
               and path.is_dir() and not path.is_symlink())
        if root.is_dir() else []
    )
    return [home for home in dict.fromkeys([default, *children, *sorted(registered_homes())]) if home.is_dir()]


def require_idle_homes(homes: list[Path]) -> None:
    busy = []
    for home, running in scan_codex_homes(homes).items():
        if running:
            pids = ", ".join(str(pid) for pid, _ in running)
            busy.append(f"{home}（PID {pids}）")
    if busy:
        raise RuntimeError("请先退出以下 Home 的 Codex：" + "、".join(busy))


@contextmanager
def lock_thread_writer(home: Path, thread_id: str):
    """Coordinate with Codex's native thread writer while updating local session indexes or Goal state."""
    thread_id = str(uuid.UUID(thread_id))
    directory = home / "thread-writer-locks"
    directory.mkdir(exist_ok=True)
    if directory.is_symlink():
        raise ValueError(f"会话写锁目录不能是软链接：{directory}")
    # Share the coordination lock while opening the thread lock. Codex takes
    # exclusive coordination before removing stale lock files.
    flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW
    try:
        with os.fdopen(os.open(directory / ".coordination.lock", flags, 0o600), "rb+") as guard:
            fcntl.flock(guard, fcntl.LOCK_SH | fcntl.LOCK_NB)
            with os.fdopen(os.open(directory / f"{thread_id}.lock", flags, 0o600), "rb+") as writer:
                fcntl.flock(writer, fcntl.LOCK_EX | fcntl.LOCK_NB)
                yield
    except BlockingIOError:
        raise RuntimeError(f"{home} 的会话 {thread_id} 正在写入或清理锁，暂不更新会话") from None


def selected_codex_home() -> Path:
    from codex_auto.cli import load_settings
    from codex_auto.homes import active_home

    return active_home(load_settings())
