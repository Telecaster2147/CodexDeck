"""Ordered RPC deletion and verified shared cleanup."""

from __future__ import annotations

import time


class ProgressReporter:
    """Live progress reporter (TTY single-line refresh, non-TTY throttled lines)."""

    def __init__(self, stream, *, enabled: bool = True):
        self.stream = stream
        self.enabled = enabled
        self.is_tty = bool(enabled and hasattr(stream, "isatty") and stream.isatty())
        self._last_len = 0
        self._last_emit = 0.0
        self._in_line = False

    def note(self, msg: str) -> None:
        if not self.enabled:
            return
        self.finish_line()
        self.stream.write(msg + "\n")
        self.stream.flush()

    def update(self, text: str, *, force: bool = False) -> None:
        if not self.enabled:
            return
        now = time.monotonic()
        if not force and (now - self._last_emit) < (0.08 if self.is_tty else 0.8):
            return
        self._last_emit = now
        if self.is_tty:
            pad = max(0, self._last_len - len(text))
            self.stream.write("\r" + text + (" " * pad))
            self.stream.flush()
            self._last_len = len(text)
            self._in_line = True
        else:
            self.stream.write(text + "\n")
            self.stream.flush()

    def finish_line(self) -> None:
        if self._in_line:
            self.stream.write("\n")
            self.stream.flush()
            self._in_line = False
            self._last_len = 0


def _fmt_duration(seconds: float) -> str:
    s = max(0, int(round(seconds)))
    if s < 60:
        return f"{s}s"
    m, rem = divmod(s, 60)
    if m < 60:
        return f"{m}m{rem:02d}s"
    h, m = divmod(m, 60)
    return f"{h}h{m:02d}m"
