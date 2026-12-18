"""Resolve names inside shared session libraries, without guessing from title text."""

import json
import math
import os
import sqlite3
import stat
from contextlib import closing
from datetime import datetime
from pathlib import Path


def timestamp(entry):
    try:
        value = datetime.fromisoformat(entry["updated_at"].replace("Z", "+00:00"))
        return value.timestamp() if value.tzinfo else float("-inf")
    except (ValueError, OSError, OverflowError):
        return float("-inf")


def history(home, only=None):
    path = home / "session_index.jsonl"
    result = {}
    if not path.is_file() or path.is_symlink() or path.stat().st_nlink != 1:
        return result
    for line in path.read_bytes().split(b"\n"):
        try:
            raw = json.loads(line)
        except (ValueError, UnicodeError):
            continue
        if not isinstance(raw, dict) or (only and raw.get("id") != only):
            continue
        entry = {k: raw.get(k) for k in ("id", "thread_name", "updated_at")}
        if all(isinstance(v, str) and v.strip() for v in entry.values()):
            result.setdefault(entry["id"], []).append(entry)
    return result


def resolve(histories):
    """A newer first title in another Home is not evidence of a rename."""
    grouped = {}
    for records in histories.values():
        for tid, rows in records.items():
            if math.isfinite(timestamp(rows[-1])):
                grouped.setdefault(tid, []).append(rows)
    winners = {}
    for tid, groups in grouped.items():
        latest = max((g[-1] for g in groups), key=timestamp)
        names = {g[-1]["thread_name"] for g in groups}
        if len(names) == 1:
            winners[tid] = latest
            continue
        # A rename must supersede a known earlier title in the same index.
        # Replicas of the earlier title may survive in other Homes. If two
        # independent edits diverged, preserve both until explicitly resolved.
        for rows in groups:
            last = rows[-1]
            if last != latest:
                continue
            earlier = {r["thread_name"] for r in rows[:-1]
                       if math.isfinite(timestamp(r)) and timestamp(r) < timestamp(last)}
            if names - {last["thread_name"]} <= earlier and all(
                g[-1]["thread_name"] == last["thread_name"]
                or timestamp(g[-1]) < timestamp(last) for g in groups
            ):
                winners[tid] = last
                break
    return winners


def _signature(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


class AppendCheckpoint:
    """Reuse only our own verified appends within a locked batch of distinct IDs."""

    def __init__(self, home, previous):
        path = home / "session_index.jsonl"
        self.signature = None
        if path.exists():
            info = path.lstat()
            if history(home) != previous or _signature(path.lstat()) != _signature(info):
                raise ValueError("会话索引已变化")
            self.signature = _signature(info)
        elif previous:
            raise ValueError("会话索引已变化")
        self.written = set()


def append_name(home, entry, expected, *, checkpoint=None):
    path = home / "session_index.jsonl"
    fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, "a+b"):
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
            raise ValueError("会话名称索引必须是独立的本地文件")
        tid = entry["id"]
        if checkpoint is not None and checkpoint.signature is None and info.st_size:
            raise ValueError("会话索引已变化")
        if checkpoint is None or tid in checkpoint.written:
            if history(home, tid).get(tid, [None])[-1] != expected:
                raise ValueError("名称已被其他窗口修改")
        elif checkpoint.signature is not None and checkpoint.signature != _signature(info):
            raise ValueError("会话索引已变化")
        if not os.path.samestat(info, path.lstat()) or os.fstat(fd).st_size != info.st_size:
            raise ValueError("会话索引已变化")
        prefix = b"\n" if info.st_size and os.pread(fd, 1, info.st_size - 1) != b"\n" else b""
        data = prefix + json.dumps(entry, ensure_ascii=False).encode() + b"\n"
        if os.write(fd, data) != len(data):
            raise OSError("会话名称记录未完整写入")
        if checkpoint is not None:
            current = os.fstat(fd)
            if current.st_size != info.st_size + len(data):
                raise ValueError("会话索引已变化")
            checkpoint.signature = _signature(current)
            checkpoint.written.add(tid)


def update_one(home: Path, db, entry, expected, *, checkpoint=None):
    """Append only this ID. Never replace a live JSONL or manufacture a thread."""
    name, tid = entry["thread_name"], entry["id"]
    if db is None:
        if expected != entry:
            append_name(home, entry, expected, checkpoint=checkpoint)
        return
    if db.is_symlink() or not db.is_file() or db.stat().st_nlink != 1:
        raise ValueError("会话数据库必须是独立的本地文件")
    with closing(sqlite3.connect(db.as_uri() + "?mode=rw", uri=True, timeout=.8)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT name FROM threads WHERE id=?", (tid,)).fetchone()
        if row and row[0] and row[0] != name and (
            not expected or row[0] != expected["thread_name"]
        ):
            raise ValueError("数据库与本地名称索引不一致")
        if expected != entry:
            append_name(home, entry, expected, checkpoint=checkpoint)
        if row and row[0] != name:
            conn.execute("UPDATE threads SET name=? WHERE id=?", (name, tid))


def prepare(home: Path, tid: str):
    from uuid import UUID

    from . import sessions
    if str(UUID(tid)) != tid:
        return
    root = (home / "sessions").resolve()
    with sessions.session_changes(wait=.5):
        peers = {h for h in sessions.managed_session_homes() if (h / "sessions").resolve() == root}
        if home not in peers or len(peers) < 2:
            return
        histories = {h: history(h, tid) for h in peers}
        winner = resolve(histories).get(tid)
        if not winner:
            return
        paths = list(root.rglob(f"rollout-*{tid}.jsonl"))
        if (len(paths) != 1 or paths[0].is_symlink() or not paths[0].resolve().is_relative_to(root)
                or sessions._rollout_metadata(paths[0]).get("id") != tid):
            return
        expected = histories[home].get(tid, [None])[-1]
        update_one(home, sessions.local_state_db(home), winner, expected)
