"""Ordered RPC deletion and verified shared cleanup."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from .sessions_scope import check_local_databases
from .sessions_store import find_history_dbs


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


def cleanup_sqlite_fallback(codex_home: Path, state_db: Path | None, thread_ids: list[str]) -> None:
    """Clean residual rows from state_*.sqlite, thread_history_*.sqlite, and session_index.jsonl."""
    if not thread_ids:
        return
    id_set = set(thread_ids)

    if state_db is not None:
        conn = sqlite3.connect(str(state_db), timeout=15.0)
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            existing_tables = {
                r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            with conn:
                for tid in thread_ids:
                    if "thread_spawn_edges" in existing_tables:
                        conn.execute(
                            "DELETE FROM thread_spawn_edges WHERE child_thread_id = ? OR parent_thread_id = ?",
                            (tid, tid),
                        )
                    if "thread_read_receipts" in existing_tables:
                        conn.execute("DELETE FROM thread_read_receipts WHERE thread_id = ?", (tid,))
                    if "session_model_ids" in existing_tables:
                        conn.execute("DELETE FROM session_model_ids WHERE session_id = ?", (tid,))
                    conn.execute("DELETE FROM threads WHERE id = ?", (tid,))
        finally:
            conn.close()

    for hist_db in find_history_dbs(codex_home):
        hconn = sqlite3.connect(str(hist_db), timeout=15.0)
        try:
            htables = {
                r[0] for r in hconn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            with hconn:
                for tid in thread_ids:
                    for tbl in (
                        "thread_items",
                        "thread_turns",
                        "thread_history_projection_state",
                        "thread_realtime_items",
                    ):
                        if tbl in htables:
                            hconn.execute(f"DELETE FROM {tbl} WHERE thread_id = ?", (tid,))
        finally:
            hconn.close()

    goal_db = codex_home / "goals_1.sqlite"
    if goal_db.is_file():
        check_local_databases(codex_home)
        with closing(sqlite3.connect(goal_db.as_uri() + "?mode=rw", uri=True, timeout=5)) as conn, conn:
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
            for table in ("thread_goal_continuation_deferrals", "thread_goals"):
                if table in tables:
                    conn.executemany(f"DELETE FROM {table} WHERE thread_id=?", [(tid,) for tid in id_set])
    markers = codex_home / "sessions" / ".codex-auto-goal-clears"
    if markers.is_dir() and not markers.is_symlink():
        for tid in id_set:
            if re.fullmatch(r"[0-9a-f-]{36}", tid):
                (markers / tid).unlink(missing_ok=True)

    # Clean session_index.jsonl if present
    idx_path = codex_home / "session_index.jsonl"
    if idx_path.is_file():
        kept_lines: list[str] = []
        changed = False
        for line in idx_path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True):
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                kept_lines.append(line)
                continue
            if isinstance(obj, dict) and obj.get("id") in id_set:
                changed = True
                continue
            kept_lines.append(line)
        if changed:
            tmp = idx_path.with_suffix(".jsonl.tmp")
            tmp.write_text("".join(kept_lines), encoding="utf-8")
            os.replace(tmp, idx_path)
