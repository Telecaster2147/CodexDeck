"""Resume a stopped Auto parent only to reap an exited frontend after PTY hangup."""

import os
import select
import signal
import subprocess
import sys
from contextlib import ExitStack, suppress

if __name__ == "__main__":
    # Isolated helper (-I -S) uses only the paired installation and stdlib.
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.realpath(__file__))))

from codexdeck_management.clean import pidfd_api


def _watch(terminal, frontend, owner, parent):
    # stdin is a cancellation pipe. Do not read the user's terminal or poll on a timer.
    poll = select.poll()
    poll.register(0, 0)
    poll.register(owner, select.POLLIN)
    poll.register(terminal, 0)
    poll.register(frontend, select.POLLIN)
    needed = {terminal: select.POLLHUP, frontend: select.POLLIN}
    while needed:
        for fd, events in poll.poll():
            if not events & needed.get(fd, 0):
                return
            poll.unregister(fd)
            del needed[fd]
    if os.getppid() != parent or poll.poll(0):
        return
    with open(f"/proc/{parent}/stat", "rb") as status:
        if status.read().rsplit(b")", 1)[1].split()[0] == b"T":
            _, send = pidfd_api()
            send(owner, signal.SIGCONT)


def start(frontend_pid):
    acquire, _ = pidfd_api()
    with ExitStack() as stack:
        tty = os.dup(sys.stdin.fileno())
        stack.callback(os.close, tty)
        frontend = acquire(frontend_pid)
        stack.callback(os.close, frontend)
        owner = acquire(os.getpid())
        stack.callback(os.close, owner)
        fds = tty, frontend, owner
        return subprocess.Popen(
            [sys.executable, "-I", "-S", __file__, *map(str, fds), str(os.getpid())],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True, pass_fds=fds, env={},
        )


def close(guard):
    if guard is not None:
        guard.stdin.close()
        with suppress(subprocess.TimeoutExpired):
            guard.wait(timeout=0.5)


if __name__ == "__main__":
    _watch(*map(int, sys.argv[1:]))
