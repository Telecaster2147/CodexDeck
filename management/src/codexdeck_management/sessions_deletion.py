"""Ordered RPC deletion and verified shared cleanup."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import time
from contextlib import ExitStack, closing
from pathlib import Path
from typing import Any

from . import sessions_delete_journal
from .sessions_catalog import session_catalogs
from .sessions_delete_guard import raw_pointers, verified_paths
from .sessions_guards import identity
from .sessions_rpc import AppServerClient
from .sessions_scope import (
    check_local_databases,
    lock_thread_writer,
    related_homes,
    require_idle_homes,
    scan_codex_processes,
    session_roots,
)
from .sessions_store import ThreadRecord, find_history_dbs, local_state_db, open_sqlite_ro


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


def order_targets_for_deletion(targets: list[ThreadRecord]) -> list[ThreadRecord]:
    """Sort targets in dependency-safe & cascade-optimal order.

    Order:
      0. sidechat (delete attached threads BEFORE parent threads)
      1. review (guardian_review)
      2. ghost (missing rollout files)
      3. archived non-subagents, ordered fork-leaf before fork-ancestor so archived fork
         chains delete cleanly AND app-server cascades their archived subagents
      4. archived subagents (skipped in 0 ms when already cascaded via thread/deleted)
      5. active subagents, deepest spawn-child first (safe for nested subagent chains)
      6. main / fork_ancestor / other (explicit delete --allow-main only)
    """
    by_id = {r.id: r for r in targets}

    # Compute fork depth within targets so fork-children (higher depth) delete before fork-ancestors
    fork_depth_cache: dict[str, int] = {}

    def _fork_depth(tid: str, stack: set[str]) -> int:
        if tid in fork_depth_cache:
            return fork_depth_cache[tid]
        rec = by_id.get(tid)
        if rec is None or not rec.forked_from_id or rec.forked_from_id not in by_id or rec.forked_from_id in stack:
            fork_depth_cache[tid] = 0
            return 0
        stack.add(tid)
        d = 1 + _fork_depth(rec.forked_from_id, stack)
        stack.discard(tid)
        fork_depth_cache[tid] = d
        return d

    # Compute spawn depth within targets for active subagents (deepest child first)
    spawn_depth_cache: dict[str, int] = {}

    def _spawn_depth(tid: str, stack: set[str]) -> int:
        if tid in spawn_depth_cache:
            return spawn_depth_cache[tid]
        rec = by_id.get(tid)
        if rec is None or not rec.parent_ids:
            spawn_depth_cache[tid] = 0
            return 0
        stack.add(tid)
        best = 0
        for pid in rec.parent_ids:
            if pid in by_id and pid not in stack:
                best = max(best, 1 + _spawn_depth(pid, stack))
        stack.discard(tid)
        spawn_depth_cache[tid] = best
        return best

    def _sort_key(rec: ThreadRecord) -> tuple[int, int, int, str]:
        if rec.category == "sidechat":
            return (0, 0, -rec.updated_at, rec.id)
        if rec.category == "review":
            return (1, 0, -rec.updated_at, rec.id)
        if rec.category == "ghost":
            return (2, 0, -rec.updated_at, rec.id)
        if rec.category == "archived":
            is_sub = (
                rec.thread_source == "subagent"
                or rec.source.startswith('{"subagent"')
            )
            if not is_sub:
                return (3, -_fork_depth(rec.id, set()), -rec.updated_at, rec.id)
            return (4, -_spawn_depth(rec.id, set()), -rec.updated_at, rec.id)
        if rec.category == "subagent":
            return (5, -_spawn_depth(rec.id, set()), -rec.updated_at, rec.id)
        return (6, -_fork_depth(rec.id, set()), -rec.updated_at, rec.id)

    return sorted(targets, key=_sort_key)


def execute_thread_deletions(
    codex_home: Path,
    state_db: Path,
    codex_bin: Path | None,
    action: str,
    targets: list[ThreadRecord],
    *,
    json_mode: bool = False,
    before_commit=None,
) -> dict[str, Any]:
    """Delete targets directly via official `codex app-server` thread/delete RPC (no backup).

    Orders deletions by dependency (sidechats first, archived parents before archived
    subagents, fork-leaves before fork-ancestors) and skips items already cascade-deleted
    via `thread/deleted` notifications.
    """
    if not targets:
        return {
            "deleted": 0,
            "failed": [],
            "rpc_deleted": 0,
            "cascaded_skipped": 0,
            "fallback_deleted": 0,
        }

    homes = related_homes(codex_home)
    sessions_delete_journal.require_no_pending(homes)
    if len(homes) > 1:
        return execute_shared_deletions(codex_home, targets, before_commit=before_commit)
    require_idle_homes(homes)
    if before_commit is not None:
        before_commit()
    if homes != related_homes(codex_home) or state_db != local_state_db(codex_home):
        raise RuntimeError("关联 Home 或原始数据库已变化，请重新预览。")
    files = session_catalogs(homes)
    _, skipped, _ = verified_paths(homes, files, targets)
    if skipped:
        raise ValueError("无法核实将删除的会话：" + "、".join(skipped.values()))
    if codex_bin is None:
        raise RuntimeError(
            "未找到官方 Codex 可执行文件（请检查 CODEX_APP_SERVER_EXECUTABLE 或 --codex-bin）。"
        )

    require_idle_homes(homes)
    ordered = order_targets_for_deletion(targets)
    progress = ProgressReporter(sys.stderr if json_mode else sys.stdout, enabled=True)

    rpc_deleted: list[str] = []
    cascaded_deleted: list[str] = []
    rpc_failed: list[tuple[ThreadRecord, str]] = []
    seen_deleted: set[str] = set()
    total = len(ordered)
    t_del = time.monotonic()
    consecutive_transport_errors = 0
    restarts_used = 0
    max_restarts = 2
    aborted_reason: str | None = None

    progress.update(f"[1/2 删除] 正在启动 codex app-server（共 {total} 条待删除）...", force=True)

    client: AppServerClient | None = None
    try:
        client = AppServerClient(codex_bin, codex_home)
        client.__enter__()

        for idx, rec in enumerate(ordered, 1):
            # If this thread's parent was already deleted, give trailing thread/deleted
            # notifications a tiny 10ms window to arrive so we skip the redundant RPC!
            parent_already_deleted = any(pid in seen_deleted for pid in rec.parent_ids)
            client.drain_notifications(wait_seconds=0.01 if parent_already_deleted else 0.0)
            seen_deleted.update(client.deleted_notifications)

            if rec.id in seen_deleted:
                cascaded_deleted.append(rec.id)
                consecutive_transport_errors = 0
            else:
                try:
                    client.delete_thread(rec.id)
                    rpc_deleted.append(rec.id)
                    seen_deleted.add(rec.id)
                    client.drain_notifications(wait_seconds=0.0)
                    seen_deleted.update(client.deleted_notifications)
                    consecutive_transport_errors = 0
                except (TimeoutError, BrokenPipeError, OSError) as exc:
                    rpc_failed.append((rec, str(exc)))
                    consecutive_transport_errors += 1
                    progress.note(
                        f"[1/2 删除] 警告：{rec.id[:12]} 通信异常（{exc}）"
                    )
                    if consecutive_transport_errors >= 3 or restarts_used >= max_restarts:
                        aborted_reason = f"连续通信异常中止（已重启 {restarts_used} 次）：{exc}"
                        for rest in ordered[idx:]:
                            rpc_failed.append((rest, "因 app-server 连续异常已提前中止"))
                        break
                    restarts_used += 1
                    progress.note(f"[1/2 删除] 正在重启 codex app-server（第 {restarts_used}/{max_restarts} 次）...")
                    try:
                        client.__exit__(None, None, None)
                    except Exception:
                        pass
                    client = AppServerClient(codex_bin, codex_home)
                    client.__enter__()
                except Exception as exc:
                    # Check whether a trailing thread/deleted notification arrived right before the error
                    client.drain_notifications(wait_seconds=0.0)
                    seen_deleted.update(client.deleted_notifications)
                    if rec.id in seen_deleted:
                        cascaded_deleted.append(rec.id)
                        consecutive_transport_errors = 0
                    else:
                        rpc_failed.append((rec, str(exc)))
                        if client.proc is None or client.proc.poll() is not None:
                            consecutive_transport_errors += 1
                            if consecutive_transport_errors >= 3 or restarts_used >= max_restarts:
                                aborted_reason = f"app-server 异常退出中止：{exc}"
                                for rest in ordered[idx:]:
                                    rpc_failed.append((rest, "因 app-server 异常退出已提前中止"))
                                break
                            restarts_used += 1
                            progress.note(f"[1/2 删除] app-server 退出，正在重启（第 {restarts_used}/{max_restarts} 次）...")
                            try:
                                client.__exit__(None, None, None)
                            except Exception:
                                pass
                            client = AppServerClient(codex_bin, codex_home)
                            client.__enter__()
                        else:
                            consecutive_transport_errors = 0

            elapsed = max(0.001, time.monotonic() - t_del)
            rate = idx / elapsed
            eta = (total - idx) / rate if rate > 0 else 0.0
            pct = idx * 100.0 / total
            ok_total = len(rpc_deleted) + len(cascaded_deleted)
            skip_note = f"(级联跳过 {len(cascaded_deleted)})" if cascaded_deleted else ""
            progress.update(
                f"[1/2 删除] [{idx:>{len(str(total))}}/{total}] {pct:5.1f}% | "
                f"成功 {ok_total}{skip_note} 失败 {len(rpc_failed)} | "
                f"{rate:4.1f}/s | 已用 {_fmt_duration(elapsed)} 剩余 ~{_fmt_duration(eta)} | "
                f"{rec.category} {rec.id[:12]}",
                force=(idx == total or idx == 1),
            )
    except KeyboardInterrupt:
        progress.finish_line()
        progress.note(
            f"[已中断] 本轮已删除 {len(rpc_deleted) + len(cascaded_deleted)}/{total} 条"
            f"（RPC {len(rpc_deleted)}，级联跳过 {len(cascaded_deleted)}）。"
        )
        raise
    finally:
        if client is not None:
            try:
                client.__exit__(None, None, None)
            except Exception:
                pass
        progress.finish_line()

    ok_count = len(rpc_deleted) + len(cascaded_deleted)
    progress.note(
        f"[1/2 删除] 完成：成功 {ok_count}/{total}"
        f"（RPC {len(rpc_deleted)}，级联跳过 {len(cascaded_deleted)}），失败 {len(rpc_failed)}"
        f"（用时 {_fmt_duration(time.monotonic() - t_del)}）"
        + (f" — {aborted_reason}" if aborted_reason else "")
    )

    progress.update("[2/2 收尾] 校验数据库残留并更新 session_index.jsonl...", force=True)

    return _reconcile_deletions(
        codex_home, state_db, progress, rpc_deleted, cascaded_deleted, rpc_failed, aborted_reason,
    )


def _reconcile_deletions(
    codex_home: Path,
    state_db: Path,
    progress: ProgressReporter,
    rpc_deleted: list[str],
    cascaded_deleted: list[str],
    rpc_failed: list[tuple[ThreadRecord, str]],
    aborted_reason: str | None,
) -> dict[str, Any]:
    # Check which targeted IDs still remain in state_*.sqlite after official RPC
    conn = open_sqlite_ro(state_db)
    try:
        remaining_ids = {
            r[0]
            for r in conn.execute("SELECT id FROM threads")
        }
    finally:
        conn.close()

    # Handle missing-file ghost threads or residual rows that official RPC couldn't remove
    fallback_candidates: list[str] = []
    still_failed: list[dict[str, str]] = []
    for rec, err_msg in rpc_failed:
        if rec.id not in remaining_ids:
            cascaded_deleted.append(rec.id)
        elif not rec.rollout_exists and not aborted_reason:
            fallback_candidates.append(rec.id)
        else:
            still_failed.append({"id": rec.id, "error": err_msg})

    # Also clean up residual spawn edges / session_index entries for rpc_deleted IDs if any remain
    all_rpc_and_cascaded = list(dict.fromkeys(rpc_deleted + cascaded_deleted))
    residual_after_rpc = [tid for tid in all_rpc_and_cascaded if tid in remaining_ids]
    fallback_all = list(dict.fromkeys(fallback_candidates + residual_after_rpc))

    fallback_deleted: list[str] = []
    if fallback_all:
        running = scan_codex_processes(codex_home)
        if running and fallback_candidates:
            for tid in fallback_candidates:
                still_failed.append(
                    {
                        "id": tid,
                        "error": f"官方 RPC 无法删除缺文件幽灵会话，且检测到运行中的 Codex 进程 {running}，已跳过本地 SQLite 清理。",
                    }
                )
        else:
            cleanup_sqlite_fallback(codex_home, state_db, fallback_all)
            fallback_deleted = fallback_all

    # Also strip deleted IDs from session_index.jsonl if official RPC left them behind
    all_deleted = set(all_rpc_and_cascaded) | set(fallback_deleted)
    idx_path = codex_home / "session_index.jsonl"
    if idx_path.is_file() and all_deleted:
        kept: list[str] = []
        changed = False
        for line in idx_path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True):
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                kept.append(line)
                continue
            if obj.get("id") in all_deleted:
                changed = True
                continue
            kept.append(line)
        if changed:
            tmp = idx_path.with_suffix(".jsonl.tmp")
            tmp.write_text("".join(kept), encoding="utf-8")
            os.replace(tmp, idx_path)

    progress.finish_line()
    progress.note("[2/2 收尾] 校验完成。")

    return {
        "deleted": len(all_deleted),
        "rpc_deleted": len(set(rpc_deleted) - set(residual_after_rpc)),
        "cascaded_skipped": len(set(cascaded_deleted) - set(residual_after_rpc)),
        "fallback_deleted": len(fallback_deleted),
        "failed": still_failed,
    }


def execute_shared_deletions(home: Path, targets: list[ThreadRecord], *, before_commit=None) -> dict[str, Any]:
    affected = {}
    if targets:
        homes = related_homes(home)
        sessions_delete_journal.require_no_pending(homes)
        require_idle_homes(homes)
        with ExitStack() as locks:
            for item in sorted(homes):
                for tid in sorted({row.id for row in targets}):
                    locks.enter_context(lock_thread_writer(item, tid))
            if before_commit is not None:
                before_commit()
            if homes != related_homes(home):
                raise RuntimeError("关联 Home 已变化，请重新预览。")
            catalogs = session_catalogs(homes)
            paths, skipped, raw = verified_paths(homes, catalogs, targets)
            if skipped:
                raise ValueError("无法核实将删除的会话：" + "、".join(skipped.values()))
            # A peer without a local threads row can still have related metadata.
            for item in homes:
                roots = session_roots(item)
                affected[item] = [row.id for row in targets if row.id in raw[item] or (
                    row.rollout_exists and any(paths[row.id].is_relative_to(root) for root in roots)
                )]
            originals = {row.id: identity(paths[row.id]) for row in targets if row.rollout_exists}
            require_idle_homes(homes)
            journal = sessions_delete_journal.prepare(home, homes, paths, affected)
            require_idle_homes(homes)
            if homes != related_homes(home) or any(raw_pointers(item, paths) != raw[item] for item in homes):
                raise RuntimeError("关联 Home 或原始索引已变化，请重新预览。")
            for rec in order_targets_for_deletion(targets):
                path = paths[rec.id]
                if rec.rollout_exists:
                    if originals[rec.id] != identity(path):
                        raise RuntimeError(f"会话正文已变化，请重新预览：{rec.id}")
                    path.unlink()
                    sessions_delete_journal.sync_directory(path.parent)
            sessions_delete_journal.finish_new(home, related_homes(home), journal)
    return {
        "deleted": len(targets), "failed": [], "rpc_deleted": 0,
        "cascaded_skipped": 0, "fallback_deleted": 0, "shared_deleted": len(targets),
        "affected_homes": [str(item) for item, ids in affected.items() if ids],
    }
