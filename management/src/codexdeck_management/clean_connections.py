"""Read-only checks for clients attached to a managed daemon's Unix sockets."""

import os
import stat
from pathlib import Path


def daemon_connection_issue(pid: int, proc: Path = Path("/proc")) -> str | None:
    directory = proc / str(pid)
    try:
        fd_sockets = set()
        for fd in (directory / "fd").iterdir():
            try:
                link = fd.readlink().as_posix()
            except FileNotFoundError:
                continue
            if link.startswith("socket:[") and link.endswith("]"):
                fd_sockets.add(link[8:-1])
        with (directory / "net/unix").open(errors="surrogateescape") as table:
            next(table)
            endpoints = [row.rstrip("\n").split(maxsplit=7) for row in table]
        # Accepted sockets inherit the listener path. Pending accepts have a
        # path too, but no inode yet. Match that case against this daemon's
        # own listener; matching another listener only errs on protection.
        streams = [row for row in endpoints if len(row) == 8 and row[4] == "0001"]
        listeners = {row[7] for row in streams if row[6] in fd_sockets and row[3] == "00010000"}
        for row in streams:
            accepted = row[5] == "03" and row[6] in fd_sockets
            pending = row[5] == "02" and row[6] == "0" and row[7] in listeners
            if accepted or pending:
                return "受管 daemon 的 Unix 控制连接仍然存在"
    except (OSError, StopIteration):
        return "无法确认受管 daemon 的 Unix 连接状态"
    return None


def private_auto_socket(pid: int, parent: int, remote: str, proc: Path = Path("/proc")) -> bool:
    """Verify an explicitly private bridge and its parent's open runtime directory."""
    if not remote.startswith("unix:///"):
        return False
    path = Path(remote.removeprefix("unix://"))
    if path.name != "tui.sock":
        return False
    try:
        env = (proc / str(pid) / "environ").read_bytes().split(b"\0")
        if [value for value in env if value.startswith(b"CODEXDECK_PRIVATE_BRIDGE=")] != [
            b"CODEXDECK_PRIVATE_BRIDGE=" + os.fsencode(path)
        ]:
            return False
        node = path.lstat()
        directory = path.parent.resolve(strict=True)
        info = directory.stat()
        marker = (directory / ".codex-auto-runtime-v1").lstat()
        user = os.getuid()
        if (not directory.name.startswith(".ca-") or info.st_uid != user
                or stat.S_IMODE(info.st_mode) != 0o700
                or not stat.S_ISSOCK(node.st_mode) or node.st_uid != user
                or not stat.S_ISREG(marker.st_mode) or marker.st_size
                or stat.S_IMODE(marker.st_mode) != 0o600 or marker.st_uid != user):
            return False
        for fd in (proc / str(parent) / "fd").iterdir():
            try:
                if os.path.samestat(info, fd.stat()):
                    return True
            except FileNotFoundError:
                continue
    except (OSError, RuntimeError, ValueError):
        pass
    return False
