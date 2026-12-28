"""Fresh advisory occupancy check before opening a log database for maintenance."""

import os
from collections import defaultdict
from pathlib import Path

_NATIVE = {"codex", "chatgpt", "codex-code-mode", "codex-code-mode-host", "codex-app-server"}


def _native(entry: Path) -> bool:
    try:
        if (entry / "comm").read_text(errors="replace").strip().lower() in _NATIVE:
            return True
    except OSError:
        pass
    try:
        if entry.joinpath("exe").readlink().name.removesuffix(" (deleted)").lower() in _NATIVE:
            return True
    except OSError:
        pass
    try:
        with (entry / "cmdline").open("rb") as stream:
            args = stream.read(8192).split(b"\0")
    except OSError:
        return False
    name = Path(os.fsdecode(args[0])).name.lower()
    return name in _NATIVE or (
        name in {"node", "nodejs"} and len(args) > 1
        and Path(os.fsdecode(args[1])).name in {"codex", "codex.js"}
    )


def _locations(entry: Path):
    env = {}
    for item in (entry / "environ").read_bytes().split(b"\0"):
        key, _, value = item.partition(b"=")
        if key in (b"HOME", b"CODEX_HOME", b"CODEX_SQLITE_HOME"):
            if key in env:
                raise ValueError
            env[key] = os.fsdecode(value)
    default = Path(env.get(b"HOME") or Path.home())
    for raw in (env.get(b"CODEX_HOME") or default / ".codex", env.get(b"CODEX_SQLITE_HOME")):
        if raw:
            path = Path(raw)
            if path.parts and path.parts[0] == "~":
                path = default.joinpath(*path.parts[1:])
            if not path.is_absolute():
                path = (entry / "cwd").resolve(strict=True) / path
            yield path.resolve()


def _identity(path: Path):
    info = path.stat()
    return info.st_dev, info.st_ino


def busy_logs(homes: list[Path], proc_root: Path = Path("/proc")) -> dict[Path, str]:
    """Check same-user descriptors including non-Codex readers and SQLite sidecars."""
    if not homes:
        return {}
    busy = {}
    targets = defaultdict(set)
    files = defaultdict(set)
    for home in homes:
        try:
            targets[home.resolve()].add(home)
            for suffix in ("", "-wal", "-shm", "-journal"):
                try:
                    files[_identity(home / ("logs_2.sqlite" + suffix))].add(home)
                except FileNotFoundError:
                    continue
        except (OSError, RuntimeError):
            busy[home] = "unverified"

    unknown = False
    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return dict.fromkeys(homes, "unverified")
    for entry in entries:
        if not entry.name.isdecimal():
            continue
        try:
            lines = (entry / "status").read_text(errors="replace").splitlines()
            uid = next(line.split()[1] for line in lines if line.startswith("Uid:"))
            if int(uid) != os.getuid() or any(
                line.startswith("State:") and line.split()[1] == "Z" for line in lines
            ):
                continue
        except (OSError, StopIteration, ValueError, IndexError):
            try:
                if entry.stat().st_uid != os.getuid():
                    continue
            except OSError:
                unknown |= _native(entry)
                continue
            unknown |= _native(entry)
        native = _native(entry)
        if native:
            try:
                for path in _locations(entry):
                    busy.update(dict.fromkeys(targets.get(path, ()), "active"))
            except (OSError, ValueError, RuntimeError):
                unknown |= entry.exists()
        try:
            for fd in (entry / "fd").iterdir():
                try:
                    matches = files.get(_identity(fd))
                except (FileNotFoundError, ProcessLookupError):
                    continue
                except OSError:
                    unknown |= native
                    continue
                if matches:
                    busy.update(dict.fromkeys(matches, "active"))
        except OSError:
            unknown |= native and entry.exists()
    if unknown:
        for home in homes:
            busy.setdefault(home, "unverified")
    return busy
