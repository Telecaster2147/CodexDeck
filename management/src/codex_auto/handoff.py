"""Follow late quota stops in the old Home without starting duplicate child turns."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from uuid import UUID, uuid4

from codexdeck_management.sessions import find_history_dbs, find_state_db

from .quota_events import _quota_error, sqlite_version
from .storage import log_note


def _reader(path: Path) -> sqlite3.Connection:
    if path.is_symlink():
        raise ValueError("non-local history")
    return sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.1)


def _children(source: Path, parent: str) -> dict[str, tuple[str, tuple[str, ...]]]:
    found = {}
    pending = [(parent, ())]
    seen = {parent}
    with closing(_reader(find_state_db(source))) as db:
        while pending and len(seen) <= 64:
            ancestor, chain = pending.pop()
            rows = db.execute(
                "SELECT t.id,t.rollout_path FROM thread_spawn_edges e JOIN threads t "
                "ON t.id=e.child_thread_id WHERE e.parent_thread_id=? AND e.status='open' "
                "AND t.thread_source='subagent' AND t.archived=0 AND t.history_mode='paginated' "
                "AND (SELECT count(*) FROM thread_spawn_edges x WHERE x.child_thread_id=t.id)=1 "
                "ORDER BY t.updated_at DESC LIMIT 64", (ancestor,),
            )
            for tid, path in rows:
                if tid in seen or not path or len(seen) > 64:
                    continue
                try:
                    if str(UUID(tid)) != tid:
                        continue
                except (ValueError, TypeError, AttributeError):
                    continue
                seen.add(tid)
                lineage = chain + (ancestor,)
                found[tid] = (path, lineage)
                pending.append((tid, lineage))
    return found


def _latest(db, tid):
    return db.execute(
        "SELECT turn_id,status,completed_at,error_json FROM thread_turns "
        "WHERE thread_id=? ORDER BY rollout_ordinal DESC LIMIT 1", (tid,),
    ).fetchone()


def _late_turns(source: Path, destination: Path, parent: str, since: int) -> set[tuple[str, str]]:
    root = (source / "sessions").resolve(strict=True)
    if source == destination or root != (destination / "sessions").resolve(strict=True):
        return set()
    old, new = _children(source, parent), _children(destination, parent)
    if not old.keys() & new.keys():
        return set()
    found = set()
    with closing(_reader(find_history_dbs(source)[0])) as before, closing(
        _reader(find_history_dbs(destination)[0])
    ) as after:
        for tid in old.keys() & new.keys():
            failed = _latest(before, tid)
            if not failed or failed[1] != "failed" or not failed[2] or failed[2] < since:
                continue
            recent = _latest(after, tid)
            if recent and (recent[0] != failed[0] or recent[1] not in {"inProgress", "failed"}):
                continue
            path = Path(old[tid][0])
            if (old[tid][1] != new[tid][1] or not path.resolve().is_relative_to(root)
                    or not path.samefile(new[tid][0])):
                continue
            if recent and recent[1] == "failed" and not _quota_error(
                json.loads(recent[3] or "{}")
            ):
                continue
            if failed[0] and _quota_error(json.loads(failed[3] or "{}")):
                found.add((tid, failed[0]))
    return found


def late_stops(source: Path, destination: Path, parent: str, since: int) -> set[str]:
    return {tid for tid, _ in _late_turns(source, destination, parent, since)}


class Handoff:
    def __init__(self, source: Path, target: Path, parent: str, repair: Callable[[], bool], *,
                 reported: frozenset[tuple[str, str]] = frozenset(), since: int | None = None):
        self.source, self.target, self.parent = source, target, parent
        self.since = int(time.time()) - 15 if since is None else since
        self.deadline = time.monotonic() + 300
        self.repair = repair
        self.seen: set[tuple[str, str]] = set(reported)
        self.ids: set[str] = set()
        self._quiet_source: tuple | None = None

    def _source_version(self) -> tuple:
        state = find_state_db(self.source)
        history = find_history_dbs(self.source)[0]
        return state, sqlite_version(state), history, sqlite_version(history)

    def _has_recent_failure(self) -> bool:
        # Only cache absence on the source. A target may change ownership or
        # repair a missing path without any change to the source database.
        version = self._source_version()
        if version == self._quiet_source:
            return False
        self._quiet_source = None
        children = _children(self.source, self.parent)
        with closing(_reader(version[2])) as db:
            db.execute("BEGIN")
            for tid in children:
                latest = _latest(db, tid)
                if latest and latest[1] == "failed" and latest[2] and latest[2] >= self.since:
                    return True
        if version == self._source_version():
            self._quiet_source = version
        return False

    def poll(self, turn: str) -> dict | None:
        if time.monotonic() > self.deadline:
            return None
        try:
            if not self._has_recent_failure():
                return None
            failed = _late_turns(self.source, self.target, self.parent, self.since) - self.seen
            if not failed or not self.repair():
                return None
            # A user or the first continuation may have already woken this child.
            failed &= _late_turns(self.source, self.target, self.parent, self.since)
        except (OSError, ValueError, IndexError, TypeError, sqlite3.Error):
            return None
        if not failed:
            return None
        self.seen.update(failed)
        request_id = f"deck-handoff-{uuid4()}"
        self.ids.add(request_id)
        log_note(self.target, f"子代理迟到额度失败 · 历史已复核 {len(failed)} 条")
        text = (
            "旧 Home 中以下子代理最后一轮因额度耗尽停止：" + "、".join(sorted(tid for tid, _ in failed))
            + "。请检查当前状态和已落盘结果。仅对仍然中断、任务未完成的子代理，"
              "在当前 Home 优先唤醒原代理，确认无法恢复时再重开。不要重复执行已经完成的工作。"
        )
        return {"id": request_id, "method": "turn/steer", "params": {
            "threadId": self.parent, "expectedTurnId": turn,
            "input": [{"type": "text", "text": text}],
        }}


def _candidates(source: Path, root: str, since: int, *, observed=frozenset()):
    """Return possible turns, never treat an open edge alone as live evidence."""
    candidates = []
    children = _children(source, root)
    if not children:
        return candidates
    directory = (source / "sessions").resolve(strict=True)
    with closing(_reader(find_history_dbs(source)[0])) as history:
        for tid, (raw, chain) in reversed(children.items()):
            try:
                path = Path(raw)
                if not path.is_file() or not path.resolve().is_relative_to(directory):
                    continue
                row = _latest(history, tid)
                if not row or not isinstance(row[0], str) or not row[0]:
                    continue
                if (row[1] == "inProgress"
                        or (row[1] == "completed" and (tid, row[0]) in observed)
                        or (row[1] == "failed" and row[2] and row[2] >= since
                            and _quota_error(json.loads(row[3] or "{}")))):
                    candidates.append((tid, chain[-1], path, row[0], row[1]))
            except (TypeError, ValueError, OSError):
                continue
    return candidates


def settle_children(source: Path, root: str, since: int, request, *, grace: float = 1.0,
                    candidates=None, witnessed=None):
    """Quiesce only confirmed active turns on the original connection."""
    if candidates is None:
        candidates = _candidates(source, root, since)
    result = {tid: "额度中断" if status == "failed" else "未确认停止"
              for tid, _, _, turn, status in candidates
              if witnessed is None or (tid, turn) in witnessed or status == "failed"}
    running = [item for item in candidates if item[-1] == "inProgress"]
    if not running or request is None:
        return result
    deadline = time.monotonic() + 5
    sequence = 1

    def rpc(method, **params):
        nonlocal sequence
        if time.monotonic() >= deadline:
            raise TimeoutError
        sequence += 1
        return request(sequence, method, params)

    def latest(tid):
        page = rpc("thread/turns/list", threadId=tid, limit=1, sortDirection="desc")
        return (page.get("data") or [{}])[0]

    time.sleep(grace)
    for tid, parent, path, expected, _ in running:
        try:
            thread = rpc("thread/read", threadId=tid, includeTurns=False).get("thread") or {}
            if (thread.get("id") != tid or thread.get("parentThreadId") != parent
                    or not thread.get("path") or not path.samefile(thread["path"])):
                continue
            turn = latest(tid)
            if turn.get("id") != expected:
                continue
            if turn.get("status") == "inProgress":
                status = thread.get("status") or {}
                if status.get("type") != "active":
                    continue
                result[tid] = "未确认停止"
                if status.get("activeFlags"):
                    continue
                rpc("turn/interrupt", threadId=tid, turnId=expected)
                for _attempt in range(4):
                    turn = latest(tid)
                    if turn.get("id") != expected or turn.get("status") != "inProgress":
                        break
                    time.sleep(0.1)
            if turn.get("id") != expected:
                continue
            if turn.get("status") == "completed":
                if tid in result:
                    result[tid] = "已完成"
            elif turn.get("status") == "interrupted" and tid in result:
                result[tid] = "已中断"
            elif tid in result and turn.get("status") == "failed" and _quota_error(turn.get("error")):
                result[tid] = "额度中断"
        except TimeoutError:
            break
        except (ValueError, AttributeError, OSError, TypeError, KeyError, IndexError):
            continue
    return result


def receipt(states: dict[str, str]) -> str:
    if not states:
        return ""
    lines = ["切换前已核对子代理。仅恢复仍有未完成任务且已停止的原代理。"
             "已完成的只取结果。未确认停止的先查状态，不得重复启动。"]
    for status in ("已中断", "额度中断", "未确认停止", "已完成"):
        ids = [tid for tid, value in states.items() if value == status]
        if ids:
            lines.append(f"{status}：" + "、".join(ids))
    return "\n".join(lines)
