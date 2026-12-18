"""Group library rows by physical rollout while retaining local index identity."""

from __future__ import annotations

import shlex
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from codex_auto.homes import home_path, list_homes

from . import sessions
from .maintenance_backend import homes


@dataclass(frozen=True)
class Entry:
    key: str
    thread: str
    record: sessions.ThreadRecord | None
    copies: dict[Path, sessions.ThreadRecord]
    file_homes: dict[Path, Path]
    path: Path | None
    size: int
    conflict: bool
    empty: bool = False

    @property
    def name(self) -> str:
        if self.empty:
            if not self.record:
                return "空会话 · 缺索引"
            return "空会话 · 保护中" if self.record.protected else "空会话 · 已满 24h"
        return self.record.display_name() if self.record else self.thread

    @property
    def workspace(self) -> str:
        return self.record.cwd if self.record else ""

    @property
    def category(self) -> str:
        if self.empty:
            return "empty"
        return self.record.category if self.record else "unindexed"

    @property
    def missing(self) -> set[Path]:
        return self.file_homes.keys() - self.copies.keys()

    @property
    def home(self) -> Path:
        return next(iter(self.copies or self.file_homes))


@dataclass(frozen=True)
class Library:
    homes: list[Path]
    entries: list[Entry]
    total_bytes: int
    total_files: int


def read_library() -> Library:
    scope = homes()
    catalogs = sessions.session_catalogs(scope)
    indexed, empty_paths = sessions.classified_libraries(scope, catalogs)
    paths = {}
    copies = defaultdict(dict)
    file_homes = defaultdict(dict)
    thread_keys = defaultdict(set)
    for home in scope:
        for tid, files in catalogs[home].items():
            for path, _ in files:
                stat = catalogs[home].headers[path].info
                key = (stat.st_dev, stat.st_ino)
                paths[key] = catalogs[home].physical[path], stat.st_size
                file_homes[key][home] = path
                thread_keys[tid].add(key)
        if home not in indexed:
            continue
        for record in indexed[home][1]:
            key = (home, record.id)
            if record.rollout_exists:
                info = catalogs[home].headers[Path(record.rollout_path)].info
                key = (info.st_dev, info.st_ino)
            copies[key][home] = record
            thread_keys[record.id].add(key)
    entries = []
    for tid, keys in thread_keys.items():
        physical = keys & paths.keys()
        for key in sorted(keys, key=str):
            rows = copies[key]
            filename, size = paths.get(key, (None, 0))
            record = max(rows.values(), key=lambda row: row.updated_at, default=None)
            entries.append(Entry(str(key), tid, record, rows, file_homes[key], filename, size,
                                 len(physical) > 1, filename in empty_paths))
    entries.sort(key=lambda entry: (-(entry.record.updated_at if entry.record else 0), entry.thread, entry.key))
    return Library(scope, entries, sum(size for _, size in paths.values()), len(paths))


def entry_display_name(entry: Entry, lang: str = "zh") -> str:
    """Return a localized display title for a library entry."""
    if lang != "en":
        return entry.name
    if entry.empty:
        if not entry.record:
            return "Empty · unindexed"
        return "Empty · protected (<24h)" if entry.record.protected else "Empty · 24h+ eligible"
    return entry.record.display_name() if entry.record else entry.thread


def _raw_index(home: Path, thread: str) -> tuple | None:
    state = sessions.local_state_db(home)
    if state is None:
        return None
    with closing(sessions.open_sqlite_ro(state)) as conn:
        return conn.execute("SELECT rollout_path, archived FROM threads WHERE id=?", (thread,)).fetchone()


def _alias(home: Path, thread: str) -> str:
    path = home / "session_index.jsonl"
    if not path.is_file():
        return ""
    return sessions.read_thread_names(home).get(thread, {}).get("thread_name", "")


def _goal(home: Path, thread: str) -> tuple | None:
    path = home / "goals_1.sqlite"
    if not path.is_file():
        return None
    with closing(sessions.open_sqlite_ro(path)) as conn:
        exists = conn.execute("SELECT 1 FROM sqlite_master WHERE name='thread_goals'").fetchone()
        if not exists:
            return None
        return conn.execute("SELECT status, objective FROM thread_goals WHERE thread_id=?", (thread,)).fetchone()


def detail(entry: Entry, home: Path, *, lang: str = "zh") -> tuple[str, str, str]:
    en = lang == "en"
    anomalies = []
    healthy = []
    options = sorted(entry.file_homes.keys() | entry.copies.keys())
    aliases = set()
    parents = set()
    forks = set()
    goals = []
    for peer in options:
        row = entry.copies.get(peer)
        if row is None:
            anomalies.append(f"{peer.name} · {'Missing SQLite index' if en else '缺失 SQLite 索引'}")
            continue
        flags = []
        raw = _raw_index(peer, entry.thread)
        if raw:
            path, archived = raw
            on_disk = entry.file_homes.get(peer)
            if on_disk and (not path or Path(path).resolve() != on_disk.resolve()):
                flags.append(f"{'Stale index path' if en else '旧索引路径'} {path}")
            if on_disk and bool(archived) != ("archived_sessions" in on_disk.relative_to(peer).parts):
                flags.append("Archive mismatch" if en else "归档状态不一致")
        alias = _alias(peer, entry.thread)
        if alias:
            aliases.add(alias)
        if alias and alias != row.name:
            flags.append(f"{'Alias pending align' if en else '别名待对齐'} {alias}")
        sep = ", " if en else "，"
        (anomalies if flags else healthy).append(peer.name + (" · " + sep.join(flags) if flags else ""))
        parents.update(row.parent_ids)
        forks.update(row.fork_protected_by)
        try:
            goal = _goal(peer, entry.thread)
        except (OSError, sessions.sqlite3.Error):
            goals.append(f"{peer.name} · {'Unreadable' if en else '无法读取'}")
        else:
            if goal:
                goals.append(f"{peer.name} · {goal[0]} · {goal[1]}")
    if entry.conflict:
        anomalies.insert(
            0,
            "This thread ID maps to distinct physical rollout files." if en
            else "该线程 ID 对应不同物理正文。",
        )
    if forks:
        anomalies.append(("Fork deps: " if en else "Fork 依赖：") + ", ".join(sorted(forks)))
    if not entry.path:
        anomalies.append("Rollout body missing." if en else "正文缺失。")
    none_word = "none" if en else "无"
    goal_sep = "; " if en else "；"
    summary = [
        entry_display_name(entry, lang), entry.thread, *anomalies, "",
        f"{'Body' if en else '正文'} {entry.path or none_word} · {sessions.fmt_size(entry.size)}",
        f"{'Parent' if en else '父会话'} {', '.join(sorted(parents)) or none_word}",
        f"{'Forked from' if en else 'Fork 来源'} "
        f"{entry.record.forked_from_id if entry.record and entry.record.forked_from_id else none_word}",
        f"{'Alias' if en else '别名'} {', '.join(sorted(aliases)) or none_word}",
        "Goal " + (goal_sep.join(goals) if goals else ("none" if en else "无记录")),
        (f"Healthy indexes: {len(healthy)} Home(s)" if en else f"索引一致 Home {len(healthy)} 个"),
    ]
    if entry.empty:
        summary.append(
            "Initialization metadata only, no chat turns. All linked Homes are re-verified before pruning."
            if en else "仅初始化元数据，无聊天回合。清理前会复核全部关联 Home。"
        )
        return "\n".join(summary), "\n".join(healthy), "\n"
    managed = next((name for name in list_homes() if home_path(name) == home), None)
    prefix = (["codex-auto", "--auto-home", managed] if managed
              else ["env", f"CODEX_HOME={home}", "codex-auto"])
    args = [*prefix, "-C", entry.workspace or str(home), "resume", entry.thread]
    resume = shlex.join(args) if all(arg.isprintable() for arg in args) else ""
    if entry.missing:
        suggestion = "Suggestion: fill missing index & visibility" if en else "建议：补齐索引及可见性"
    elif entry.category in {"main", "subagent"}:
        suggestion = "Suggestion: preview subagent tree & history repair" if en else "建议：预览子代理树及分页历史修复"
    elif anomalies:
        suggestion = "Suggestion: preview visibility alignment" if en else "建议：预览可见性对齐"
    else:
        suggestion = ""
    return "\n".join(summary), "\n".join(healthy), f"{resume}\n{suggestion}"
