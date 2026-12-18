"""Paged history reconciliation and Home preservation."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import uuid
from contextlib import ExitStack, closing
from pathlib import Path

from .sessions_catalog import session_files
from .sessions_goals import GoalClear, collect_goals, goal_revision, read_goals, sync_goals
from .sessions_rollouts import rollout_version
from .sessions_rpc import AppServerClient
from .sessions_scope import (
    check_local_databases,
    lock_thread_writer,
    managed_session_homes,
    related_homes,
    require_idle_homes,
)
from .sessions_spawn import _scoped_rows, repair_spawn_index, spawn_plan
from .sessions_store import (
    find_history_dbs,
    find_state_db,
    local_state_db,
    open_sqlite_ro,
    resolve_codex_bin,
)

HISTORY_TABLES = {
    "thread_turns": ("turn_id",),
    "thread_items": ("turn_id", "item_id"),
    "thread_realtime_items": ("item_id",),
    "thread_history_projection_state": (),
}


def history_layout(db: sqlite3.Connection) -> dict[str, tuple[str, ...]]:
    return {table: tuple(row[1] for row in db.execute(f"PRAGMA table_info({table})"))
            for table in HISTORY_TABLES}


def history_snapshot(db, tid, layout):
    return {
        table: {
            tuple(row[fields.index(key)] for key in keys): tuple(row)
            for row in db.execute(f"SELECT {', '.join(fields)} FROM {table} WHERE thread_id=?", (tid,))
        }
        for table, keys in HISTORY_TABLES.items() if (fields := layout[table])
    }


def projection_position(snapshot, layout):
    table = "thread_history_projection_state"
    row = snapshot.get(table, {}).get(())
    if row is None:
        return None
    return tuple(row[layout[table].index(key)]
                 for key in ("next_rollout_byte_offset", "next_rollout_ordinal"))


TURN_COMPLETION_FIELDS = (
    "completed_at", "duration_ms", "final_agent_item_id",
    "rollout_end_ordinal", "rollout_end_byte_offset",
)


def extends_history(previous, incoming, layout):
    old_pos = projection_position(previous, layout)
    new_pos = projection_position(incoming, layout)
    for table, rows in previous.items():
        if table == "thread_history_projection_state":
            continue
        for key, row in rows.items():
            candidate = incoming.get(table, {}).get(key)
            if candidate == row:
                continue
            if table != "thread_turns" or candidate is None or not old_pos or not new_pos:
                return False
            old = dict(zip(layout[table], row))
            new = dict(zip(layout[table], candidate))
            if old["status"] != "inProgress" or new["status"] not in {"completed", "failed", "interrupted"}:
                return False
            allowed = {"status", *TURN_COMPLETION_FIELDS}
            if new["status"] == "failed":
                allowed.add("error_json")
                try:
                    error = json.loads(new.get("error_json"))
                except (TypeError, ValueError):
                    return False
                if not isinstance(error, dict) or not isinstance(error.get("message"), str) or not error["message"].strip():
                    return False
            changed = {name for name in old if old[name] != new[name]}
            if changed - allowed or any(
                old[name] is not None for name in changed - {"status"}
            ):
                return False
            end_offset, end_ordinal = new.get("rollout_end_byte_offset"), new.get("rollout_end_ordinal")
            if not (
                type(end_offset) is int and old_pos[0] < end_offset <= new_pos[0]
                and type(end_ordinal) is int and old_pos[1] <= end_ordinal < new_pos[1]
                and type(new.get("completed_at")) is int
            ):
                return False
            final_item = new.get("final_agent_item_id")
            if final_item is not None and (*key, final_item) not in incoming.get("thread_items", {}):
                return False
    return True


def repair_spawn_history(home: Path, root: str | None, binary: Path | None, *, execute: bool, plan=None):
    if plan is not None and not plan[2]:
        return 0, 0
    if plan is None or execute:
        plan = spawn_plan(home, root, plan)
    catalog, files, expected = plan
    if not expected:
        return 0, 0
    repaired = conflicts = 0
    with ExitStack() as stack:
        donors = []
        for peer in related_homes(home):
            if peer == home or (state := local_state_db(peer)) is None:
                continue
            check_local_databases(peer)
            history = find_history_dbs(peer)
            if not history:
                continue
            with closing(open_sqlite_ro(state)) as conn:
                paths = dict(_scoped_rows(
                    conn, "SELECT id, rollout_path FROM threads WHERE history_mode='paginated'", "id",
                    expected,
                ))
            db = stack.enter_context(closing(open_sqlite_ro(history[0])))
            db.execute("BEGIN")
            donors.append((history[0].name, db, history_layout(db), paths))
        if not donors:
            return 0, 0

        targets = find_history_dbs(home)
        if not targets and execute:
            if binary is None:
                raise FileNotFoundError("找不到用于初始化历史库的原生 Codex")
            with AppServerClient(binary, home, timeout=15):
                pass
            catalog, files, expected = spawn_plan(home, root, plan)
            targets = find_history_dbs(home)
        if not targets:
            if execute:
                raise RuntimeError(f"原生 Codex 未建立历史库：{home}")
            return 0, 0

        target = targets[0]
        if execute:
            db = stack.enter_context(closing(sqlite3.connect(
                target.as_uri() + "?mode=rw", uri=True, timeout=5,
            )))
        else:
            db = stack.enter_context(closing(open_sqlite_ro(target)))
        layout = history_layout(db)
        state = find_state_db(home)
        with closing(open_sqlite_ro(state)) as conn:
            paginated = {row[0] for row in _scoped_rows(
                conn, "SELECT id FROM threads WHERE history_mode='paginated'", "id", expected,
            )}

        for tid in sorted(expected.keys() & paginated):
            path = files[tid][0]
            rollout = catalog.physical[path]
            info = rollout.stat()
            if rollout_version(info) != rollout_version(catalog.headers[path].info):
                conflicts += 1
                continue
            size = info.st_size
            previous = history_snapshot(db, tid, layout)
            old_pos = projection_position(previous, layout) or (0, 0)
            options = []
            for filename, donor, schema, paths in donors:
                if (filename != target.name or schema != layout or not paths.get(tid)
                        or Path(paths[tid]).resolve() != rollout):
                    continue
                incoming = history_snapshot(donor, tid, layout)
                pos = projection_position(incoming, layout)
                if (incoming.get("thread_items") and pos is not None
                        and old_pos[0] <= pos[0] <= size and old_pos[1] <= pos[1]
                        and (pos != old_pos or not previous.get("thread_items"))):
                    options.append((pos, incoming))
            if not options:
                continue
            _, incoming = max(options, key=lambda option: option[0])
            if (not extends_history(previous, incoming, layout) or any(
                    not extends_history(other, incoming, layout) for _, other in options)):
                conflicts += 1
                continue
            if not execute:
                repaired += 1
                continue
            with lock_thread_writer(home, tid), db:
                db.execute("BEGIN IMMEDIATE")
                if history_snapshot(db, tid, layout) != previous:
                    conflicts += 1
                    continue
                if path.resolve() != rollout or rollout_version(rollout.stat()) != rollout_version(info):
                    conflicts += 1
                    continue
                for table, rows in incoming.items():
                    fields = layout[table]
                    if table == "thread_history_projection_state":
                        db.execute(f"DELETE FROM {table} WHERE thread_id=?", (tid,))
                    additions = [
                        row for key, row in rows.items()
                        if table == "thread_history_projection_state" or key not in previous[table]
                    ]
                    if table == "thread_turns":
                        updates = [
                            row for key, row in rows.items()
                            if key in previous[table] and row != previous[table][key]
                        ]
                        if updates:
                            positions = [fields.index(name) for name in
                                         ("status", *TURN_COMPLETION_FIELDS, "error_json") if name in fields]
                            assignments = ", ".join(f"{fields[index]}=?" for index in positions)
                            db.executemany(
                                f"UPDATE thread_turns SET {assignments} WHERE thread_id=? AND turn_id=?",
                                [tuple(row[index] for index in positions) + (tid, row[fields.index("turn_id")])
                                 for row in updates],
                            )
                    if additions:
                        db.executemany(
                            f"INSERT INTO {table} ({', '.join(fields)}) "
                            f"VALUES ({', '.join('?' for _ in fields)})", additions,
                        )
                if history_snapshot(db, tid, layout) != incoming:
                    raise RuntimeError(f"校验子代理分页历史失败：{tid}")
            repaired += 1
    return repaired, conflicts


def cmd_repair_spawn_index(args: argparse.Namespace) -> int:
    if args.all_homes and args.thread_id:
        raise ValueError("--all 不能与会话 ID 同时使用")
    root = str(uuid.UUID(args.thread_id)) if args.thread_id else None
    homes = managed_session_homes() if args.all_homes else [args.codex_home]
    # During resume the target daemon is already running. Scoped repairs lock
    # only the changed threads. Whole-library writes still require idle peers.
    if args.execute and root is None:
        require_idle_homes(list(dict.fromkeys(peer for home in homes for peer in related_homes(home))))
    failed = False
    results = []
    for home in homes:
        try:
            check_local_databases(home)
            plan = spawn_plan(home, root)
            rows, edges = repair_spawn_index(home, root, execute=args.execute, plan=plan)
            history, conflicts = repair_spawn_history(
                home, root, resolve_codex_bin(args.codex_bin, home), execute=args.execute, plan=plan,
            )
            results.append({"codex_home": str(home), "thread_id": root, "rows": rows,
                            "edges": edges, "history": history, "conflicts": conflicts})
            if not args.json and (rows or edges or history or conflicts or root is None):
                mode = "已修复" if args.execute else "待修复"
                print(f"{home} · {mode}会话行 {rows}，父子关系 {edges}，分页历史 {history}，"
                      f"保留有冲突的历史 {conflicts}")
        except (ValueError, OSError, RuntimeError, sqlite3.Error) as exc:
            failed = True
            print(f"错误：{home} · {exc}", file=sys.stderr)
    if args.json:
        print(json.dumps(results, ensure_ascii=False))
    return 2 if failed else 0


def cmd_preserve_home(args: argparse.Namespace) -> int:
    source = args.codex_home
    target = (Path.home() / ".codex").resolve()
    if source == target or source.is_symlink() or not source.is_dir():
        raise ValueError("请选择独立的子 Home")
    for home in (source, target):
        check_local_databases(home)
    require_idle_homes([source])
    src_files, dst_files = session_files(source), session_files(target)
    for tid, entries in src_files.items():
        if len(entries) != 1 or len(dst_files.get(tid, [])) != 1:
            raise ValueError(f"会话未共享或不唯一，请先同步：{tid}")
        if entries[0][0].resolve() != dst_files[tid][0][0].resolve():
            raise ValueError(f"会话未共享，请先同步：{tid}")
    target_db = local_state_db(target)
    if target_db is None and not read_goals(source) and not find_history_dbs(source):
        return 0
    if target_db is None:
        raise ValueError("主 Home 缺少会话数据库")
    with closing(open_sqlite_ro(target_db)) as conn:
        target_ids = {row[0] for row in conn.execute("SELECT id FROM threads")}
    src_goals = read_goals(source)
    for tid in src_goals:
        if tid not in src_files:
            raise ValueError(f"Goal 缺少共享会话正文：{tid}")
        if tid not in target_ids:
            raise ValueError(f"主 Home 缺少 Goal 会话索引，请先同步：{tid}")
    goals = collect_goals([target, source]) if src_goals else {}
    binary = resolve_codex_bin(args.codex_bin, target)
    history = find_history_dbs(source)
    if history:
        target_history = find_history_dbs(target)
        if not target_history or target_history[0].name != history[0].name:
            raise ValueError("主 Home 历史数据库版本不一致")
        with closing(open_sqlite_ro(history[0])) as donor, closing(
            sqlite3.connect(target_history[0].as_uri() + "?mode=rw", uri=True, timeout=5)
        ) as dest:
            donor.execute("BEGIN")
            source_layout, target_layout = history_layout(donor), history_layout(dest)
            if source_layout != target_layout or any(not cols for cols in source_layout.values()):
                raise ValueError("分页历史结构不一致")
            ids = set()
            for table in HISTORY_TABLES:
                ids.update(row[0] for row in donor.execute(f"SELECT DISTINCT thread_id FROM {table}"))
            plans = []
            for tid in ids:
                if tid not in src_files or tid not in dst_files:
                    raise ValueError(f"分页历史缺少共享会话正文：{tid}")
                if tid not in target_ids:
                    raise ValueError(f"主 Home 缺少会话索引，请先同步：{tid}")
                old = history_snapshot(dest, tid, target_layout)
                new = history_snapshot(donor, tid, source_layout)
                old_pos = projection_position(old, target_layout) or (0, 0)
                new_pos = projection_position(new, source_layout) or (0, 0)
                if extends_history(new, old, source_layout) and all(
                    before >= after for before, after in zip(old_pos, new_pos)
                ):
                    continue
                if not extends_history(old, new, source_layout) or any(
                    after < before for before, after in zip(old_pos, new_pos)
                ):
                    raise ValueError(f"分页历史存在冲突：{tid}")
                if new_pos[0] > src_files[tid][0][0].stat().st_size:
                    raise ValueError(f"分页历史偏移超过会话文件：{tid}")
                plans.append((tid, old, new))
            with ExitStack() as locks:
                for tid, _, _ in sorted(plans):
                    locks.enter_context(lock_thread_writer(target, tid))
                with dest:
                    dest.execute("BEGIN IMMEDIATE")
                    for tid, old, new in plans:
                        if history_snapshot(dest, tid, target_layout) != old:
                            raise ValueError(f"主 Home 历史发生变化：{tid}")
                        for table, rows in new.items():
                            fields = target_layout[table]
                            if table == "thread_history_projection_state":
                                dest.execute(f"DELETE FROM {table} WHERE thread_id=?", (tid,))
                            if table == "thread_turns":
                                for key, row in rows.items():
                                    if key in old[table] and old[table][key] != row:
                                        positions = [fields.index(name) for name in
                                                     ("status", *TURN_COMPLETION_FIELDS, "error_json")
                                                     if name in fields]
                                        dest.execute(
                                            "UPDATE thread_turns SET " +
                                            ", ".join(f"{fields[pos]}=?" for pos in positions) +
                                            " WHERE thread_id=? AND turn_id=?",
                                            tuple(row[pos] for pos in positions) + (tid, key[0]),
                                        )
                            additions = [row for key, row in rows.items()
                                         if table == "thread_history_projection_state" or key not in old[table]]
                            if additions:
                                dest.executemany(f"INSERT INTO {table} ({', '.join(fields)}) VALUES "
                                                 f"({', '.join('?' for _ in fields)})", additions)
                        if history_snapshot(dest, tid, target_layout) != new:
                            raise ValueError(f"分页历史校验失败：{tid}")
    count = sync_goals(target, goals, binary, execute=True, lock_target_thread=True)
    protected_goals = read_goals(target)
    for tid in src_goals:
        expected = goals.get(src_files[tid][0][0].resolve())
        if isinstance(expected, GoalClear):
            continue
        saved = protected_goals.get(tid)
        if not expected or not saved or goal_revision(saved[0]) < goal_revision(expected[0]):
            raise ValueError(f"主 Home 的 Goal 校验失败：{tid}")
    print(f"已保护分页历史和 Goal，Goal 更新 {count} 条")
    return 0
