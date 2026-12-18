"""Shared tree linking and per-Home synchronization."""

from __future__ import annotations

import argparse
import filecmp
import io
import json
import os
import re
import shutil
import stat as stat_mode
import tempfile
import tomllib
from contextlib import redirect_stdout
from pathlib import Path

from .sessions_catalog import home_map, library_key, session_catalogs, session_files
from .sessions_goals import sync_goal_catalog, sync_goals
from .sessions_history import repair_spawn_history
from .sessions_index import (
    align_thread_names,
    collect_thread_names,
    import_missing_indexes,
    missing_session_ids,
    portable_index_rows,
    rebuild_session_index,
    repair_rollout_locations,
    scoped_thread_names,
)
from .sessions_scope import (
    SHARED_SESSION_DIRS,
    atomic_json,
    check_local_databases,
    linked_home_registry,
    managed_session_homes,
    registered_homes,
    related_homes,
    require_idle_homes,
)
from .sessions_store import local_state_db, resolve_codex_bin
from .sessions_visibility import cmd_align


def _session_tree(root: Path) -> list[Path]:
    if not root.exists():
        return []
    files = []

    def fail(error: OSError) -> None:
        raise error

    for directory, dirs, names in os.walk(root, onerror=fail, followlinks=False):
        for name in dirs + names:
            path = Path(directory) / name
            mode = path.lstat().st_mode
            if stat_mode.S_ISREG(mode):
                files.append(path.relative_to(root))
            elif not stat_mode.S_ISDIR(mode):
                raise ValueError(f"会话树包含链接或特殊文件：{path}")
    return files


def _sync_plan(source: Path, targets: list[Path]) -> list[tuple[Path, Path, list[Path]]]:
    plans = []
    seen: dict[Path, Path] = {}
    for name in SHARED_SESSION_DIRS:
        root = source / name
        if root.is_symlink() or (root.exists() and not root.is_dir()):
            raise ValueError(f"共享源须为实际目录：{root}")
        seen.update((root / rel, root / rel) for rel in _session_tree(root))
        for home in targets:
            entry = home / name
            if entry.is_symlink():
                if entry.resolve() != root:
                    raise ValueError(f"已有链接指向其他位置：{entry}")
                continue
            if entry.exists() and not entry.is_dir():
                raise ValueError(f"目标不是目录：{entry}")
            additions = []
            for rel in _session_tree(entry):
                dest = root / rel
                previous = seen.get(dest)
                if previous is not None:
                    if not filecmp.cmp(previous, entry / rel, shallow=False):
                        raise ValueError(f"会话文件内容冲突：{previous} 与 {entry / rel}")
                else:
                    seen[dest] = entry / rel
                    additions.append(rel)
            plans.append((entry, root, additions))
    # Existing source files already passed the tree walk. Only additions can
    # introduce a file/directory conflict. Check each ancestor once.
    checked = set()
    for dest, origin in seen.items():
        if dest == origin:
            continue
        for parent in dest.parents:
            if parent in checked:
                break
            if parent in seen or parent.is_file():
                raise ValueError(f"会话文件与目录冲突：{dest}")
            checked.add(parent)
        if dest.is_dir():
            raise ValueError(f"会话文件与目录冲突：{dest}")
    return plans


def _install_session_links(plans: list[tuple[Path, Path, list[Path]]]) -> list[Path]:
    backups = []
    for entry, root, additions in plans:
        root.mkdir(mode=0o700, exist_ok=True)
        for rel in additions:
            dest = root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=dest.parent, prefix=".sync-") as staged:
                shutil.copy2(entry / rel, staged.name)
                os.link(staged.name, dest)
        saved = None
        if entry.exists():
            backup = Path(tempfile.mkdtemp(prefix=".session-sync-backup-", dir=entry.parent))
            saved = backup / entry.name
            entry.rename(saved)
        try:
            entry.symlink_to(root, target_is_directory=True)
        except OSError:
            if saved is not None:
                saved.rename(entry)
            raise
        if saved is not None:
            if any(saved.iterdir()):
                backups.append(saved)
            else:
                saved.rmdir()
                saved.parent.rmdir()
    return backups


def cmd_align_homes(args: argparse.Namespace) -> int:
    known = managed_session_homes()
    homes = known if args.align_all else [args.codex_home]
    if not homes:
        raise ValueError("没有找到 Codex Home")
    peers = homes if args.align_all else related_homes(args.codex_home)
    if args.execute:
        require_idle_homes(peers)
        for home in homes:
            check_local_databases(home)
    catalogs = session_catalogs(peers)
    scoped = dict(scoped_thread_names(peers, catalogs))
    # Goal keys follow the physical file even for partly shared libraries.
    canonical = {}
    goal_files = {}
    for peer in peers:
        key = library_key(peer)
        if key not in canonical:
            canonical[key] = {
                tid: [(path.resolve(), archived) for path, archived in paths]
                for tid, paths in catalogs[peer].items()
            }
        goal_files[peer] = canonical[key]
    goals = sync_goal_catalog(peers, None, catalogs=goal_files, persist=args.execute)
    gaps = home_map(homes, lambda home: missing_session_ids(home, catalogs[home]))
    results = []
    status = 0
    for home in homes:
        per_home = argparse.Namespace(**vars(args))
        per_home.codex_home = home
        missing = gaps[home]
        catalog = catalogs[home]
        if not args.json:
            print(f"\nHome：{home}（缺失 SQLite 会话索引 {len(missing)} 条）")
        if args.execute and missing:
            binary = resolve_codex_bin(args.codex_bin, home)
            if binary is None:
                raise FileNotFoundError("找不到原生 Codex")
            rebuild_session_index(home, binary, missing)
        copied = sync_goals(home, goals, resolve_codex_bin(args.codex_bin, home) if args.execute else None,
                            execute=args.execute, catalog=goal_files[home])
        if not args.json:
            print(f"Goal {'已同步' if args.execute else '待同步'}：{copied} 条")
        if local_state_db(home) is None:
            results.append({"codex_home": str(home), "missing_indexes": len(missing), "state_db": None, "goals": copied})
            if not args.json:
                print("该 Home 尚无本地会话数据库。")
            continue
        locations = repair_rollout_locations(home, execute=args.execute, catalog=catalog)
        local, names, name_conflicts = scoped[home]
        renamed = align_thread_names(home, names, local, execute=args.execute)
        if name_conflicts and not args.json:
            print(f"保留冲突名称 {name_conflicts} 条，请在目标会话用 /rename 明确名称")
        history = conflicts = 0
        if args.with_subagent_history:
            history, conflicts = repair_spawn_history(
                home, None, resolve_codex_bin(args.codex_bin, home) if args.execute else None,
                execute=args.execute,
            )
        if not args.json:
            label = "已补齐" if args.execute else "待补齐"
            if args.with_subagent_history:
                print(f"子代理分页历史{label}：{history} 条，保留有冲突的历史 {conflicts} 条")
            print(f"会话路径与归档状态需对齐：{locations} 条")
            print(f"会话重命名{'已对齐' if args.execute else '待对齐'}：{renamed} 条")
        if args.json:
            output = io.StringIO()
            with redirect_stdout(output):
                code = cmd_align(per_home, catalog=catalog)
            result = json.loads(output.getvalue())
            result["missing_indexes"] = len(missing)
            result["goals"] = copied
            result["rollout_locations"] = locations
            result["subagent_history_repaired" if args.execute else "subagent_history_pending"] = history
            result["thread_name_conflicts"] = name_conflicts
            result["subagent_history_conflicts"] = conflicts
            result["thread_names_aligned" if args.execute else "thread_names_pending"] = renamed
            results.append(result)
        else:
            code = cmd_align(per_home, catalog=catalog)
        status = max(status, code)
    if args.json and results:
        print(json.dumps(results if args.align_all else results[0], ensure_ascii=False, indent=2))
    return status


def sync_home_scope(args: argparse.Namespace) -> list[Path]:
    source = args.codex_home
    targets = []
    if args.all_homes:
        if args.targets:
            raise ValueError("--all 与指定目标 Home 二选一")
        if source != (Path.home() / ".codex").resolve():
            raise ValueError("--all 请明确指定主 Home：--codex-home ~/.codex")
        managed = Path.home() / ".multicodex"
        if managed.is_symlink():
            raise ValueError("~/.multicodex 必须是实际目录")
        if managed.is_dir():
            targets = sorted(
                path.resolve() for path in managed.iterdir()
                if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}", path.name)
                and not path.is_symlink() and path.is_dir()
            )
    for value in args.targets:
        if value == ".codex":
            path = Path.home() / value
        elif re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}", value):
            path = Path.home() / ".multicodex" / value
        else:
            path = Path(value).expanduser()
        targets.append(path.resolve())
    if not targets:
        raise ValueError("没有可同步的子 Home，请指定目标或使用 --all")
    homes = [source, *targets]
    if len(set(homes)) != len(homes) or any(not home.is_dir() for home in homes):
        raise ValueError("请指定不同且已存在的 Codex Home")
    if any(home in other.parents for home in homes for other in homes):
        raise ValueError("Codex Home 不能互相嵌套")
    return homes


def cmd_sync_homes(args: argparse.Namespace) -> int:
    source, *targets = homes = sync_home_scope(args)
    if not args.execute:
        plans = _sync_plan(source, targets)
        if args.json:
            catalogs = session_catalogs(homes)
            print(json.dumps({
                "source": str(source), "homes": [str(home) for home in homes],
                "links": [{"entry": str(entry), "root": str(root),
                           "preserve_directory": entry.is_dir() and any(entry.iterdir()),
                           "files": [str(rel) for rel in sorted(additions)]}
                          for entry, root, additions in plans],
                "with_subagent_history": args.with_subagent_history,
                "missing_indexes": {str(home): len(ids) for home, ids in
                                    home_map(homes, lambda home: missing_session_ids(home, catalogs[home])).items()},
            }, ensure_ascii=False))
            return 0
        print(f"预览：共享源 {source}")
        for entry, root, additions in plans:
            print(f"  {entry} → {root}（合入 {len(additions)} 个文件）")
        print("执行时将为每个 Home 更新本地索引、会话名称和 Goal。"
              "子代理分页历史按会话恢复，或通过 --with-subagent-history 全量补齐。使用 -e 执行。")
        return 0

    if os.environ.get("CODEX_SQLITE_HOME"):
        raise ValueError("请取消 CODEX_SQLITE_HOME 覆盖，以便各 Home 使用自己的数据库")
    for home in homes:
        config = home / "config.toml"
        if config.exists() and "sqlite_home" in tomllib.loads(config.read_text(encoding="utf-8")):
            raise ValueError(f"请先取消 sqlite_home 覆盖：{config}")
        for path in home.glob("*.sqlite*"):
            info = path.lstat()
            if not stat_mode.S_ISREG(info.st_mode) or info.st_nlink > 1:
                raise ValueError(f"数据库须为独立的本地文件：{path}")
    binary = resolve_codex_bin(args.codex_bin, source)
    if binary is None:
        raise FileNotFoundError("找不到原生 Codex")
    require_idle_homes(list(dict.fromkeys(peer for home in homes for peer in related_homes(home))))
    plans = _sync_plan(source, targets)
    backups = _install_session_links(plans)
    if not args.json:
        for backup in backups:
            print(f"原目录已保留：{backup}")
    known = set(registered_homes())
    managed = Path.home() / ".multicodex"
    custom = {home for home in homes if home != (Path.home() / ".codex").resolve()
              and home.parent != managed}
    if custom - known:
        atomic_json(linked_home_registry(), sorted(str(home) for home in known | custom))
    indexes, authoritative = collect_thread_names(homes)
    catalog = session_files(source)
    unresolved = (set().union(*indexes.values()) & catalog.keys()) - authoritative.keys()
    if unresolved and not args.json:
        print(f"保留未决会话名称 {len(unresolved)} 条，未按时间覆盖。")
    if not args.json:
        print(f"检查 {len(homes)} 个 Home，共享会话 {len(catalog)} 条，正在核对 Goal…", flush=True)
    goals = sync_goal_catalog(homes, catalog)
    # Large SQLite result sets contend on Python row conversion. Parallelize
    # independent import transactions, not iteration over every existing row.
    missing = {home: missing_session_ids(home, catalog) for home in homes}
    needed = sorted(set().union(*missing.values()))
    candidates = portable_index_rows(homes, catalog, needed) if needed else {}

    def import_local(home):
        added = import_missing_indexes(home, missing[home], candidates, catalog)
        return added, missing_session_ids(home, missing[home]) if added else missing[home]

    imports = home_map((home for home in homes if missing[home]), import_local)
    for index, home in enumerate(homes, 1):
        added, remaining = imports.get(home, (0, set()))
        if not args.json:
            print(f"[{index}/{len(homes)}] {home.name} · 补入 {added} 条，原生补建 {len(remaining)} 条", flush=True)
        rebuild_session_index(home, binary, remaining)
        repair_rollout_locations(home, execute=True, catalog=catalog)
    names_updated = home_map(homes if authoritative else [], lambda home: align_thread_names(
        home, authoritative, indexes[home], execute=True,
    ))
    goal_entries = {tid: paths for tid, paths in catalog.items()
                    if len(paths) == 1 and paths[0][0] in goals}
    synced = []
    for home in homes:
        renamed = names_updated.get(home, 0)
        copied = sync_goals(home, goals, binary, execute=True, catalog=goal_entries)
        if not args.json:
            print(f"已更新本地索引：{home}（会话名称 {renamed} 条，Goal {copied} 条）")
        history, conflicts = 0, 0
        if args.with_subagent_history:
            history, conflicts = repair_spawn_history(home, None, binary, execute=True)
            if not args.json:
                print(f"子代理分页历史 {history} 条，保留有冲突的历史 {conflicts} 条")
        synced.append({"codex_home": str(home), "names": renamed, "goals": copied,
                       "history": history, "conflicts": conflicts})
    if args.json:
        print(json.dumps({"homes": synced, "unresolved_names": len(unresolved), "retained": [str(path) for path in backups]},
                         ensure_ascii=False))
    return 0
