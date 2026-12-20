"""Keep one native TUI and its private listener alive during a Home handoff."""

from __future__ import annotations

import signal
import threading
from contextlib import ExitStack, contextmanager

from . import terminal_guard
from .processes import restore_terminal, terminate_process_tree


def tui_version(params: object) -> tuple[int, ...]:
    info = params.get("clientInfo") if isinstance(params, dict) else None
    if not isinstance(info, dict) or info.get("name") != "codex-tui":
        return ()
    parts = str(info.get("version")).split("-", 1)[0].split(".")
    if len(parts) != 3 or not all(p.isdecimal() and len(p) < 8 for p in parts):
        return ()
    return tuple(map(int, parts))


def supports_input_recovery(params: object) -> bool:
    return tui_version(params) >= (0, 177, 3)


class RotationWindow:
    """The TUI owns its drafts. Never reconstruct them from terminal input."""

    def __init__(self):
        self.rotation_group = None
        self.stack = ExitStack()
        self.ready = threading.Condition()
        self.bridge = None
        self.socket = None
        self.closed = False
        self.process = self.guard = self.terminal = None
        self.last_interrupt = None

    def __call__(self, connection):
        # During index/Goal preparation a reconnect may arrive early. Only
        # a fully configured bridge is allowed to receive the handshake.
        with self.ready:
            self.ready.wait_for(lambda: self.closed or self.bridge is not None, timeout=8)
            bridge = self.bridge
        if bridge is None:
            connection.close(1013, "Preparing session")
        else:
            bridge(connection)

    @contextmanager
    def attach(self, serve, home, bridge):
        if self.socket is None:
            self.socket = self.stack.enter_context(serve(home, self))
        try:
            yield self.socket, bridge
        finally:
            with self.ready:
                self.bridge = None
            bridge.close()
            # Prevent old connection teardown from overlapping the next
            # generation. A blocked backend must not stall rotation forever.
            if bridge.backend_lock.acquire(timeout=3):
                bridge.backend_lock.release()

    def publish(self, bridge):
        with self.ready:
            self.bridge = bridge
            self.ready.notify_all()

    def retain(self, process, guard, terminal, interrupt):
        self.process, self.guard, self.terminal = process, guard, terminal
        if self.last_interrupt is None:
            self.last_interrupt = interrupt

    def release(self):
        self.process = self.guard = None

    def close(self):
        with self.ready:
            if self.closed:
                return
            self.closed = True
            self.bridge = None
            self.ready.notify_all()
        try:
            if self.process is not None:
                terminal_guard.close(self.guard)
                running = self.process.poll() is None
                if running:
                    terminate_process_tree(self.process, 3.0)
                restore_terminal(self.terminal, leave_alt_screen=running)
                self.release()
        finally:
            if self.last_interrupt is not None:
                signal.signal(signal.SIGINT, self.last_interrupt)
            self.stack.close()
