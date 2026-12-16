"""Correlate a Goal pause with one observed quota-failed turn."""

import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path


def _read(home: Path, thread: str):
    path = home / "goals_1.sqlite"
    try:
        if not path.is_file() or path.is_symlink():
            return None
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.1)) as db:
            return db.execute(
                "SELECT goal_id, created_at_ms, status, updated_at_ms FROM thread_goals WHERE thread_id=?",
                (thread,),
            ).fetchone()
    except (OSError, sqlite3.Error):
        return None


@dataclass(frozen=True)
class QuotaPause:
    source: Path
    thread: str
    turn: str
    identity: tuple
    observed_ms: int

    def matches(self, target: Path) -> bool:
        row = _read(self.source, self.thread)
        return bool(
            row and row[:2] == self.identity and row[2] == "paused"
            and type(row[3]) is int and abs(row[3] - self.observed_ms) <= 5000
            and _read(target, self.thread) == row
        )


class RunningGoal:
    def __init__(self, home: Path):
        self.home = home
        self.active = None

    def client(self, message):
        if message.get("method") in {
            "thread/goal/set", "thread/goal/clear", "turn/interrupt",
            "thread/resume", "thread/start", "thread/fork",
        }:
            self.active = None

    def observe(self, events, message):
        if not events.active or not events.running_turn:
            return
        thread = events.active[0]
        method = message.get("method")
        params = message.get("params")
        if not isinstance(params, dict) or params.get("threadId") != thread:
            return
        if method == "thread/goal/cleared":
            self.active = None
        if method not in ("turn/started", "thread/goal/updated"):
            return
        goal = params.get("goal")
        if method == "thread/goal/updated" and isinstance(goal, dict) and goal.get("status") == "paused":
            return
        row = _read(self.home, thread)
        self.active = (thread, events.running_turn, row[:2]) if row and row[2] == "active" else None

    def proof(self, thread, turn):
        if turn and self.active and self.active[:2] == (thread, turn):
            return QuotaPause(self.home, thread, turn, self.active[2], time.time_ns() // 1_000_000)
        return None
