"""Read-only operational event stream for codex-auto and Codex quota events."""

from __future__ import annotations

import os
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from .constants import AUTO_DIR
from .homes import home_label
from .storage import latest_log_db, log_sequence


def boot_time() -> int:
    for line in Path("/proc/stat").read_text().splitlines():
        if line.startswith("btime "):
            return int(line.split()[1])
    raise ValueError("无法读取系统开机时间")


def running_codex(boot: int) -> list[str]:
    rows = []
    for path in Path("/proc").iterdir():
        if not path.name.isdecimal():
            continue
        try:
            if path.stat().st_uid != os.getuid() or (path / "comm").read_text().strip() != "codex":
                continue
            stat = (path / "stat").read_text()
            fields = stat[stat.rindex(")") + 2 :].split()
            if fields[0] in {"Z", "X"}:
                continue
            start = boot + int(fields[19]) / os.sysconf("SC_CLK_TCK")
            rows.append((start, int(path.name)))
        except (OSError, ValueError, IndexError):
            continue
    return [
        f"PID {pid}  启动 {time.strftime('%H:%M:%S', time.localtime(start))}"
        f"  已运行 {int(max(0, time.time() - start) // 60)} 分钟"
        for start, pid in sorted(rows)
    ]


class EventWatch:
    """Poll local state and print events. It never starts or controls Codex."""

    def __init__(self, home: Path, interval: float = 1.0):
        self.home = home
        self.label = home_label(home)
        self.interval = max(0.2, interval)
        self.last_log_id = 0
        self.log_path = AUTO_DIR / "codex-auto.log"
        self.log_identity = None
        self.log_offset = 0
        self.recent: dict[str, float] = {}
        self.events: list[str] = []
        self.backlog: dict[str, tuple[str, int]] | None = None
        self.database = latest_log_db(home)
        self.database_identity = None
        self.started_at = max(boot_time(), time.time() - 900)

    def queue(self, message: str, key: str) -> None:
        if self.backlog is not None:
            first, count = self.backlog.get(key, (message, 0))
            self.backlog[key] = first, count + 1
            return
        now = time.monotonic()
        self.recent = {k: ts for k, ts in self.recent.items() if now - ts < 30}
        if key not in self.recent:
            self.recent[key] = now
            self.events.append(message)

    def emit(self, message: str) -> None:
        print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)

    def auto_log(self) -> bool:
        try:
            with self.log_path.open("rb") as stream:
                info = os.fstat(stream.fileno())
                identity = (info.st_dev, info.st_ino)
                if identity != self.log_identity or info.st_size < self.log_offset:
                    self.log_offset = 0
                self.log_identity = identity
                stream.seek(self.log_offset)
                data = stream.read(64 * 1024)
                end = data.rfind(b"\n") + 1
                self.log_offset += end or (len(data) if len(data) == 64 * 1024 else 0)
        except OSError:
            return False
        for line in data[:end].decode("utf-8", errors="replace").splitlines():
            try:
                stamp = time.mktime(time.strptime(line[:21], "[%Y-%m-%d %H:%M:%S]"))
            except ValueError:
                continue
            if stamp < self.started_at:
                continue
            if f" profile={self.home} " not in line:
                continue
            key = re.sub(r"^\[[^\]]+\] ", "", line)
            key = re.sub(r"\bremaining=\d+s\b", "", key)
            display = line.replace(f" profile={self.home} ", f" profile={self.label} ", 1)
            self.queue(f"auto {display}", key)
        return len(data) == 64 * 1024

    def capacity_events(self) -> bool:
        database = latest_log_db(self.home)
        if database is None:
            return False
        try:
            info = database.stat()
            identity = (info.st_dev, info.st_ino)
            if database != self.database or identity != self.database_identity:
                self.database = database
                self.database_identity = identity
                self.last_log_id = 0
            with closing(
                sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=0.2)
            ) as connection:
                connection.execute("BEGIN")
                upper = log_sequence(connection)
                if upper is not None and upper < self.last_log_id:
                    self.last_log_id = 0
                rows = connection.execute(
                    "SELECT id, thread_id, feedback_log_body, ts FROM logs "
                    "WHERE id > ? AND ts >= ? AND target = 'codex_core::responses_retry' "
                    "ORDER BY id ASC LIMIT 100",
                    (self.last_log_id, self.started_at),
                ).fetchall()
            if upper is not None and len(rows) < 100:
                # A short read covers the entire transaction, including unrelated logs.
                self.last_log_id = upper
            elif rows:
                self.last_log_id = rows[-1][0]
            for event_id, thread_id, body, stamp in rows:
                body = str(body or "")
                if "Selected model is at capacity" in body or "serverOverloaded" in body:
                    model = re.search(r"model=([^\s,}]+)", body)
                    label = model.group(1) if model else "?"
                    self.queue(
                        f"[{time.strftime('%H:%M:%S', time.localtime(stamp))}] CAPACITY event={event_id} model={label} thread={thread_id}",
                        f"capacity:{thread_id}:{label}",
                    )
        except (OSError, sqlite3.Error):
            return False
        return len(rows) == 100

    def poll(self) -> None:
        self.capacity_events()
        self.auto_log()
        for event in self.events:
            self.emit(event)
        self.events.clear()

    def replay(self) -> None:
        self.backlog = {}
        while self.auto_log():
            pass
        while self.capacity_events():
            pass
        backlog, self.backlog = self.backlog, None
        for key, (message, count) in backlog.items():
            if count > 1:
                # A historical countdown is not the current remaining time.
                message = re.sub(r"\s+remaining=\d+s\b", "", message)
                message += f"（同类共 {count} 条）"
            self.queue(message, key)

    def run(self) -> int:
        try:
            self.emit("最近 15 分钟及后续事件 · Ctrl+C 退出")
            for instance in running_codex(boot_time()):
                self.emit(instance)
            self.replay()
            while True:
                self.poll()
                time.sleep(self.interval)
        except KeyboardInterrupt:
            return 0


def run_watch(home: Path) -> int:
    return EventWatch(home).run()
