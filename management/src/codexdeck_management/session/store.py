"""Thread records, category policy and local SQLite access."""

from __future__ import annotations

import os
import re
import shutil
import sqlite3
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

VERSION = "1.1.0"


CATEGORY_ORDER = (
    "main",
    "subagent",
    "fork_ancestor",
    "sidechat",
    "review",
    "archived",
    "ghost",
    "empty",
    "other",
)


CATEGORY_LABELS = {
    "main": "在用主会话 (protected)",
    "subagent": "活跃 Subagent",
    "fork_ancestor": "受 Fork 链保护 (protected)",
    "sidechat": "Side Chat",
    "review": "Guardian Review",
    "archived": "已归档会话 (Archived)",
    "ghost": "缺文件幽灵会话 (Ghost)",
    "empty": "空会话",
    "other": "其他未分类 (protected)",
}


DEFAULT_PRUNE_CATEGORIES = ("review", "sidechat", "archived", "ghost")


ATOMIC_COMMANDS = {
    "prune-reviews": ("review", "Guardian Review 会话"),
    "prune-sidechats": ("sidechat", "Side Chat 会话"),
    "prune-archived": ("archived", "已归档会话"),
    "prune-ghosts": ("ghost", "缺文件幽灵会话"),
    "prune-empty": ("empty", "满 24 小时且无历史或依赖的空会话"),
}


@dataclass(frozen=True)
class ThreadRecord:
    id: str
    rollout_path: str
    created_at: int
    updated_at: int
    source: str
    cwd: str
    title: str
    tokens_used: int
    archived: int
    archived_at: int | None
    agent_nickname: str | None
    agent_role: str | None
    thread_source: str | None
    name: str | None
    is_pinned: int
    attached_thread_parent_id: str | None
    rollout_exists: bool
    rollout_size: int
    category: str
    parent_ids: tuple[str, ...]
    root_main_id: str | None
    forked_from_id: str | None
    fork_protected_by: tuple[str, ...]
    protected: bool

    def display_name(self) -> str:
        if self.name:
            return self.name
        if self.agent_nickname:
            role = f"/{self.agent_role}" if self.agent_role else ""
            return f"{self.agent_nickname}{role}"
        if self.title:
            return _truncate(self.title.replace("\n", " "), 40)
        return self.id[:12]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _truncate(text: str, limit: int) -> str:
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 1)] + "…"


def fmt_size(num_bytes: int) -> str:
    value = float(max(0, num_bytes))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024.0 or unit == "TB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.2f} {unit}"
        value /= 1024.0
    return f"{num_bytes} B"


def fmt_ts(ts: int | None) -> str:
    if not ts:
        return "-"
    # Handle milliseconds vs seconds
    sec = ts / 1000.0 if ts > 10_000_000_000 else float(ts)
    try:
        return datetime.fromtimestamp(sec).strftime("%Y-%m-%d %H:%M")
    except (OSError, OverflowError, ValueError):
        return str(ts)


def find_state_db(codex_home: Path) -> Path:
    candidates: list[tuple[int, Path]] = []
    if codex_home.is_dir():
        for entry in codex_home.iterdir():
            m = re.fullmatch(r"state_(\d+)\.sqlite", entry.name)
            if m and entry.is_file():
                candidates.append((int(m.group(1)), entry))
    if not candidates:
        raise FileNotFoundError(f"在 {codex_home} 中未找到 state_*.sqlite")
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def find_history_dbs(codex_home: Path) -> list[Path]:
    result: list[tuple[int, Path]] = []
    if codex_home.is_dir():
        for entry in codex_home.iterdir():
            m = re.fullmatch(r"thread_history_(\d+)\.sqlite", entry.name)
            if m and entry.is_file():
                result.append((int(m.group(1)), entry))
    result.sort(key=lambda item: item[0], reverse=True)
    return [p for _, p in result]


def resolve_codex_bin(explicit: Path | None, codex_home: Path) -> Path | None:
    candidates: list[Path] = []
    if explicit is not None:
        candidates.append(explicit.expanduser())
    env_bin = os.environ.get("CODEX_APP_SERVER_EXECUTABLE")
    if env_bin:
        candidates.append(Path(env_bin).expanduser())
    candidates.append(codex_home / "packages" / "app-server-daemon" / "current" / "bin" / "codex")
    candidates.append(Path.home() / ".codex" / "packages" / "app-server-daemon" / "current" / "bin" / "codex")
    which = shutil.which("codex")
    if which:
        candidates.append(Path(which))
    for path in candidates:
        if path.is_file() and os.access(path, os.X_OK):
            return path
    return None


def open_sqlite_ro(db_path: Path) -> sqlite3.Connection:
    # WAL-mode files without a WAL may require a writable directory to initialize SHM.
    uri = db_path.absolute().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    try:
        conn.execute("PRAGMA schema_version").fetchone()
    except sqlite3.OperationalError:
        conn.close()
        wal = db_path.with_name(db_path.name + "-wal")
        if wal.exists() and wal.stat().st_size:
            raise
        conn = sqlite3.connect(uri + "&immutable=1", uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    return conn


def local_state_db(home: Path) -> Path | None:
    try:
        return find_state_db(home)
    except FileNotFoundError:
        return None
