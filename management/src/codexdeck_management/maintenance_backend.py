"""Read-only plans and guarded local execution for the management pages."""

from __future__ import annotations

import argparse
import io
import json
import os
import shlex
import shutil
import sqlite3
import subprocess
import sys
import threading
from collections import deque
from collections.abc import Callable
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any
from uuid import UUID

from codex_auto.space import inspect_installs

from . import clean, sessions
from .session import scope as sessions_scope
from .session import vacuum as sessions_vacuum
from .session.guards import digest, identity, quota_exclusion

PRUNE = {"prune", *sessions.ATOMIC_COMMANDS}
SESSION_ACTIONS = PRUNE | {"sync", "align", "repair-spawn-index", "prune-subagents",
                           "delete", "vacuum"}
HISTORY = {"history-stats", "prune-history", "restore-history"}
QUOTA_SAFE_PREVIEWS = PRUNE | {"clean", "vacuum", "dedup-installs", "delete",
                               "prune-subagents", "history-stats"}
COMBINATION = ("clean", "sync", "align", "vacuum")
ERRORS = (OSError, ValueError, LookupError, RuntimeError, sqlite3.Error, subprocess.TimeoutExpired)


def homes() -> list[Path]:
    selected = sessions.selected_codex_home().expanduser().resolve()
    return list(dict.fromkeys([*sessions.managed_session_homes(), *([selected] if selected.is_dir() else [])]))


def integrations() -> str:
    editor = next((name for name in ("code", "codium", "cursor") if shutil.which(name)), None)
    editor_label = f"在 {editor} 管理其 Codex 配置" if editor else "未检测到编辑器命令"
    return editor_label


def command(step: dict) -> list[str]:
    operation = step["op"]
    args = []
    home = step.get("home")
    if home and operation != "sync":
        args += ["--codex-home", home]
    if operation == "sync":
        if home:
            primary = (Path.home() / ".codex").resolve()
            if Path(home).resolve() == primary:
                raise ValueError("主 Home 是同步来源，请选择子 Home 或全部 Home。")
            args = ["--codex-home", str(primary), "sync-homes", home]
        else:
            args = ["sync"]
    elif operation == "recover":
        args.append("recover-deletions")
        if not home:
            args.append("--all")
    elif operation in HISTORY:
        args.append(operation)
        if operation == "restore-history" and not (home and step.get("thread")):
            raise ValueError("请指定恢复目标 Home 和完整线程 ID。")
        if step.get("thread"):
            args += ["--thread", str(UUID(step["thread"]))]
    elif operation == "prune-empty":
        args.append("prune-empty")
        if "targets" in step and not step["targets"]:
            raise ValueError("请先选择空会话。")
        for tid in step.get("targets", []):
            args.extend(["--id", tid])
    elif operation == "delete":
        args += ["delete", *step["targets"]]
        if step.get("allow_main"):
            args.append("--allow-main")
        if step.get("subagents"):
            args.append("--with-subagents")
    elif operation in {"prune-subagents", "repair-spawn-index"}:
        thread = step.get("thread")
        if step.get("all") is True and thread is None:
            args.append(operation)
            if not home or operation != "repair-spawn-index":
                args.append("--all")
        elif isinstance(thread, str) and thread and not step.get("all"):
            args += [operation, str(UUID(thread))]
        else:
            raise ValueError("请明确选择一棵会话树或全部会话。")
    elif operation == "vacuum":
        args.append(operation)
        if not home:
            args.append("--all-homes")
    elif operation in SESSION_ACTIONS:
        args.append(operation)
    else:
        raise ValueError(f"未知操作：{operation}")
    if operation in {"sync", "align"} and step.get("history"):
        args.append("--with-subagent-history")
    return args + ["--json"]


def cli_commands(step: dict) -> tuple[str, str | None]:
    """Return human-usable (preview_cli, execute_cli) commands matching the step."""
    operation, selected = step["op"], step.get("home")
    if operation == "clean":
        home_args = ["--home", selected] if selected else []
        return shlex.join(["codex-clean", *home_args]), shlex.join(["codex-clean", "-e", *home_args])
    if operation == "dedup-installs":
        home_args = ["--home", selected] if selected else []
        return (
            shlex.join(["codex-a", "dedup-installs", *home_args]),
            shlex.join(["codex-a", "dedup-installs", "-e", *home_args]),
        )
    base = [arg for arg in command(step) if arg != "--json"]
    if operation == "history-stats":
        return shlex.join(["codex-s", *base]), None
    return shlex.join(["codex-s", *base]), shlex.join(["codex-s", *base, "-e"])


def _cli_fields(step: dict) -> dict[str, str]:
    preview_cli, execute_cli = cli_commands(step)
    if execute_cli is None:
        return {"cli": preview_cli}
    return {"cli": execute_cli, "cli_preview": preview_cli}


def invoke(args: argparse.Namespace) -> tuple[Any, int, str]:
    output, error = io.StringIO(), io.StringIO()
    try:
        with redirect_stdout(output), redirect_stderr(error):
            code = sessions.run_command(args)
    except ERRORS as exc:
        return None, 2, str(exc)
    raw = output.getvalue()
    return (json.loads(raw) if raw.strip() else None), code, error.getvalue().strip()


def scope_for(args: argparse.Namespace, selected: str | None) -> list[Path]:
    if args.command == "recover-deletions":
        return sessions.sessions_delete_recovery.scope(args)
    if args.command in HISTORY:
        return [args.codex_home] if selected else sessions.managed_session_homes()
    if args.func is sessions.cmd_sync_homes:
        return list(dict.fromkeys(peer for home in sessions.sync_home_scope(args)
                                  for peer in sessions.related_homes(home)))
    if args.func is sessions.cmd_align_homes:
        return sessions.managed_session_homes() if args.align_all else sessions.related_homes(args.codex_home)
    if args.func is sessions.cmd_repair_spawn_index:
        return list(dict.fromkeys(peer for home in
                                 (sessions.managed_session_homes() if args.all_homes else [args.codex_home])
                                 for peer in sessions.related_homes(home)))
    if args.func is sessions.cmd_vacuum:
        return sessions_vacuum.scope(args)
    if not selected and (args.prune_all or args.all_libraries):
        return list(dict.fromkeys(peer for home in sessions.prune_scopes(args.codex_home)
                                 for peer in sessions.related_homes(home)))
    return sessions.related_homes(args.codex_home)


def rooted(scope: list[Path]) -> list:
    return [identity(home, version=False) for home in scope]


def roots(scope: list[Path]) -> list:
    return [identity(home / name, version=False) for home in scope for name in sessions.SHARED_SESSION_DIRS]


def library_rows(details: Any) -> list[dict]:
    if isinstance(details, list):
        return details
    return details.get("libraries", [details]) if isinstance(details, dict) else []


def _versions(args: argparse.Namespace, scope: list[Path], details: Any) -> list:
    paths: set[Path] = set()
    for home in scope:
        paths.update(home / name for name in ("config.toml", "session_index.jsonl", ".codex-sessions-delete.json"))
        for pattern in ("state_*.sqlite", "thread_history_*.sqlite", "goals_*.sqlite"):
            for db in home.glob(pattern):
                paths.update((db, db.with_name(db.name + "-wal")))
    for row in library_rows(details):
        for target in row.get("targets", []):
            target_path = target.get("rollout_path") if target.get("rollout_exists") else target.get("path")
            if target_path:
                paths.add(Path(target_path))
        # Sync can add another Home-local spelling of the same approved header.
        # Directory identities are checked separately in roots().
        paths.update(Path(target["rollout_path"]).resolve() for target in row.get("rollout_fixes", []))
    if args.func is sessions.cmd_sync_homes:
        for directory in {Path(root[1]) for root in roots(scope)}:
            paths.update(directory / name for name in sessions._session_tree(directory))
    return [identity(path) for path in sorted(paths)]


def _deletion_estimate(details: Any) -> dict:
    files = {}
    target_count = 0
    for row in library_rows(details):
        target_count += len(row.get("targets", []))
        for target in row.get("targets", []):
            if target["rollout_exists"]:
                info = Path(target["rollout_path"]).stat()
                files[(info.st_dev, info.st_ino)] = info.st_size
    return {"target_count": target_count, "files": len(files), "bytes": sum(files.values())}


def preview_step(step: dict, *, removable=frozenset(), extra_scope=()) -> dict:
    operation, selected = step["op"], step.get("home")
    home = Path(selected) if selected else None
    if operation == "clean":
        plan = clean.inspect_cleanup(clean.cleanup_homes(home))
        return {"step": step, "details": plan.details, "scope": plan.details["homes"],
                "issues": [f"PID {item['pid']} · {item['reason']}" for item in plan.details["blockers"]],
                "token": plan.signature, **_cli_fields(step)}
    if operation == "dedup-installs":
        details = inspect_installs(home)
        return {"step": step, "details": details, "scope": details["homes"],
                "issues": details["blockers"], "token": details["signature"],
                **_cli_fields(step)}
    argv = command(step)
    args = sessions.parse_command(argv)
    scope = sorted(set(scope_for(args, selected)) | set(extra_scope))
    issues = []
    for path in scope:
        if path.is_dir():
            sessions.check_local_databases(path)
    details, code, error = invoke(args)
    if code:
        issues.append(error or "后端报告预览失败。")
    if operation in HISTORY:
        if code or not details:
            raise RuntimeError(error or "历史预览未返回结果")
        if operation == "restore-history" and any(sessions_scope.scan_codex_homes(scope).values()):
            issues.append("目标 Home 正在使用，不能覆盖本地历史。")
        return {"step": step, "scope": list(map(str, scope)), "details": details, "issues": issues,
                **_cli_fields(step), "token": digest([step, rooted(scope), details])}
    if operation != "vacuum" or scope:
        for home, running in sessions_scope.scan_codex_homes(scope).items():
            pids = [str(pid) for pid, _ in running if pid not in removable]
            if pids:
                issues.append(f"{home} · 仍有 Codex 客户端或后台进程 PID {', '.join(pids)}")
    if operation == "vacuum" and details:
        # A preceding Clean can remove these exact processes. Avoid embedding
        # transient PID values in the affected-file fingerprint.
        details = {key: value for key, value in details.items() if key != "running"}
    estimate = {}
    if operation in PRUNE | {"delete", "prune-subagents"} and not code:
        estimate = _deletion_estimate(details)
    home_identity, root_identity = rooted(scope), roots(scope)
    versions = _versions(args, scope, details)
    return {
        "step": step, "scope": [str(path) for path in scope], "home_identity": home_identity,
        "root_identity": root_identity, "versions": versions, "details": details, "estimate": estimate,
        "issues": issues, **_cli_fields(step),
        "token": digest([step, home_identity, root_identity, versions, details]),
    }


def quota_safe_preview(steps: list[dict]) -> bool:
    if len(steps) == 1:
        return steps[0]["op"] in QUOTA_SAFE_PREVIEWS
    return bool(steps) and all(step["op"] == "delete" for step in steps)


def check_read_contention(*, allow_quota: bool = False) -> None:
    # Probe without holding either lock during a slow read-only scan.
    with sessions.session_changes(preview=True):
        if not allow_quota:
            with quota_exclusion(preview=True):
                pass


def preview(
    steps: list[dict], *, locked: bool = False, allow_quota: bool = False
) -> list[dict]:
    if not steps:
        raise ValueError("请选择至少一个维护步骤。")
    if len(steps) > 1 and [step["op"] for step in steps] != [
        name for name in COMBINATION if any(step["op"] == name for step in steps)
    ] and not all(step["op"] == "delete" for step in steps):
        raise ValueError("组合维护只支持 Clean → Sync → Align → Vacuum。")
    if allow_quota and not quota_safe_preview(steps):
        raise ValueError("此预览不能与额度查询并行。")
    if not locked:
        try:
            check_read_contention(allow_quota=allow_quota)
        except RuntimeError as exc:
            return [{"step": steps[0], "scope": [], "issues": [str(exc)], "token": "", "details": None}]
    plans = []
    removable = set()
    future_shared = set()
    for step in steps:
        try:
            plan = preview_step(step, removable=removable,
                                extra_scope=future_shared if step["op"] == "align" else ())
            if step["op"] == "sync" and step.get("home") and plan.get("details"):
                source, *targets = (Path(path) for path in plan["details"]["homes"])
                future_shared = set(sessions.related_homes(source)) | set(targets)
        except ERRORS as exc:
            plan = {"step": step, "scope": [], "issues": [str(exc)], "token": "", "details": None}
        if step["op"] == "delete" and any(
            set(plan["scope"]).intersection(previous["scope"]) for previous in plans
        ):
            plan["issues"].append("多项删除涉及同一共享库，请按 Home 分别预览并执行。")
        plans.append(plan)
        if step["op"] == "clean" and not plan["issues"]:
            removable.update(item["pid"] for item in plan["details"]["targets"])
    return plans


def _apply(plan: dict, report: Callable[[str], None]) -> tuple[Any, int, str]:
    step = plan["step"]
    if step["op"] == "clean":
        home = Path(step["home"]) if step.get("home") else None
        fresh = clean.inspect_cleanup(clean.cleanup_homes(home))
        if fresh.signature != plan["token"]:
            raise RuntimeError("后台进程身份已变化，请重新预览。")
        messages = []
        try:
            code = clean.execute_cleanup(fresh, report=messages.append)
        except ERRORS as exc:
            return messages, 2, str(exc)
        return messages, code, "" if not code else "仍有目标进程或新进程。"
    if step["op"] == "dedup-installs":
        home = Path(step["home"]) if step.get("home") else None
        return inspect_installs(home, expected=plan["token"]), 0, ""
    args = sessions.parse_command(command(step))
    args.execute = True
    if step["op"] == "vacuum":
        args.approved_vacuum = plan["details"]["targets"]
    if step["op"] in PRUNE | {"delete", "prune-subagents"}:
        args.approved_targets = {
            row.get("codex_home", str(args.codex_home)): sorted(item["id"] for item in row["targets"])
            for row in library_rows(plan["details"])
        }
    if step["op"] == "recover":
        args.approved_recovery = plan["details"]["targets"]
    if step["op"] in HISTORY:
        signature = plan["details"].get("signature")
        if not signature or step["op"] == "history-stats":
            raise RuntimeError("历史操作缺少有效的写入计划。")
        args.expected_history = signature
    if step["op"] == "prune-empty":
        args.approved_empty = {row["codex_home"]: row["targets"] for row in library_rows(plan["details"])}
    result, code, error = invoke(args)
    if not code and step["op"] in PRUNE | {"delete", "prune-subagents"}:
        report("清理完成，正在回读影响范围。")
        readback = preview_step(step) if step["op"] not in {"delete", "prune-subagents"} else None
        if isinstance(result, dict):
            remaining = _remaining_deletions(plan)
            result["remaining_confirmed_targets"] = remaining
            result["remaining_candidates"] = readback.get("estimate", {}) if readback else {}
            if remaining:
                return result, 1, "回读发现部分计划正文或本地索引仍存在。"

    return result, code, error


def _remaining_deletions(plan: dict) -> list[str]:
    by_home: dict[Path, dict[str, tuple[str, bool]]] = {}
    for row in library_rows(plan["details"]):
        for path in row.get("affected_homes", plan["scope"]):
            selected = by_home.setdefault(Path(path), {})
            selected.update({item["id"]: (item["rollout_path"], item["rollout_exists"])
                             for item in row["targets"]})
    files = sessions.session_catalogs(by_home)
    remaining = set()
    for home, selected in by_home.items():
        real_paths = sessions.session_roots(home)
        for tid, (path, existed) in selected.items():
            if existed and any(entry.resolve() == Path(path).resolve() for entry, _ in files[home].get(tid, [])):
                remaining.add(tid)
        state = sessions.local_state_db(home)
        if state is None:
            continue
        with closing(sessions.open_sqlite_ro(state)) as db:
            for tid, (path, existed) in selected.items():
                row = db.execute("SELECT rollout_path FROM threads WHERE id=?", (tid,)).fetchone()
                if not row:
                    continue
                actual = Path(row[0] or "")
                if not actual.is_absolute():
                    actual = home / actual
                resolvable = actual.resolve()
                if (existed and resolvable == Path(path).resolve()) or (
                    not existed and (
                        row[0] == path or any(resolvable.is_relative_to(root) for root in real_paths)
                    )
                ):
                    remaining.add(tid)
    return sorted(remaining)


def _journal() -> Path:
    return sessions.linked_home_registry().with_name("last-maintenance.json")


def last_run() -> dict | None:
    try:
        return json.loads(_journal().read_text())
    except (OSError, ValueError):
        return None


def _safe_reason(message: str) -> str:
    # Only fixed descriptions are durable. Paths, labels and native errors stay in memory.
    for fragment, reason in (
        ("仍有 Codex 客户端", "关联 Home 仍有客户端或后台进程"),
        ("进程身份", "后台进程身份发生变化"),
        ("正在查询或唤醒", "额度查询或唤醒占用维护锁"),
        ("写入操作正在运行", "另一项会话维护占用写锁"),
        ("数据库文件已替换", "数据库文件已替换"),
        ("数据库清单", "数据库清单发生变化"),
        ("共享根", "共享目录发生变化"),
        ("Home 身份", "Home 身份发生变化"),
        ("预期的变化", "步骤间出现未预期的文件变化"),
        ("提交前文件身份", "提交前文件身份发生变化"),
        ("操作范围或目标身份", "操作范围或目标身份发生变化"),
        ("会话删除记录", "存在未完成的删除记录"),
        ("删除收尾", "存在未完成的删除记录"),
        ("回读发现", "回读仍有待删除的正文或索引"),
        ("冲突", "数据冲突，需核对源库与目标库"),
        ("database is locked", "SQLite 正被占用"),
        ("WAL", "WAL 检查未通过"),
        ("空间不足", "剩余磁盘空间不足"),
        ("原生 Codex", "原生 Codex 不可用或初始化失败"),
    ):
        if fragment in message:
            return reason
    return "后端检查未通过，请重新预览该步骤查看详情"


def _save_status(statuses: list[dict]) -> None:
    steps = []
    for row in statuses:
        summary = {key: row[key] for key in ("op", "state")}
        if row.get("error"):
            summary["error"] = _safe_reason(row["error"])
        steps.append(summary)
    _journal().parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    sessions.atomic_json(_journal(), {"steps": steps})


def _after_step(previous: dict, current: dict, completed: dict) -> None:
    """Allow only known effects of the immediately preceding approved operation."""
    if current["issues"]:
        raise RuntimeError("；".join(current["issues"]))
    if current["token"] == previous["token"]:
        return
    if completed["step"]["op"] not in {"align", "sync"} or not previous.get("home_identity"):
        raise RuntimeError("操作范围或目标身份已变化，请重新预览。")
    if current["home_identity"] != previous["home_identity"]:
        raise RuntimeError("Home 身份已变化，请重新预览。")
    links = {}
    if completed["step"]["op"] == "sync":
        links = {item["entry"]: item["root"] for item in completed["details"]["links"]}
    old_roots = {item[0]: item for item in previous["root_identity"]}
    for item in current["root_identity"]:
        old = old_roots[item[0]]
        if item == old:
            continue
        if item[0] in links and item[1] == links[item[0]]:
            continue
        if old[2] is None and any(item[0] == target for target in links.values()) and item[0] == item[1]:
            continue
        raise RuntimeError("共享根已变化，请重新预览。")
    modified = set(completed["scope"])
    old_versions = {item[0]: item for item in previous.get("versions", [])}
    new_versions = {item[0]: item for item in current.get("versions", [])}
    for path in old_versions.keys() | new_versions.keys():
        if old_versions.get(path) == new_versions.get(path):
            continue
        name = Path(path)
        if name.suffix == ".sqlite" and path in old_versions:
            if new_versions.get(path, ())[:5] != old_versions[path][:5]:
                raise RuntimeError("数据库文件已替换，请重新预览。")
        if str(name.parent) in modified and (
            name.name == "session_index.jsonl" or name.suffix in {".sqlite", ".sqlite-wal"}
        ):
            continue
        if name.suffix == ".jsonl" and completed["step"]["op"] == "sync" and any(
            name.is_relative_to(entry) or name.is_relative_to(root) for entry, root in links.items()
        ):
            continue
        raise RuntimeError(f"维护范围出现未预期的变化，需重新预览：{name}")
    if current["step"]["op"] == "vacuum":
        old_targets = {target["path"] for target in previous["details"]["targets"]}
        if {target["path"] for target in current["details"]["targets"]} != old_targets:
            raise RuntimeError("数据库清单已改变，请重新预览压缩。")


def _versions_changed(plan):
    if "versions" not in plan:
        return False
    scope = [Path(p) for p in plan["scope"]]
    args = sessions.parse_command(command(plan["step"]))
    return (set(scope_for(args, plan["step"].get("home"))) != set(scope)
            or rooted(scope) != plan["home_identity"] or roots(scope) != plan["root_identity"]
            or _versions(args, scope, plan["details"]) != plan["versions"])


def execute(approved: list[dict], report: Callable[[str], None] = lambda _message: None) -> list[dict]:
    steps = [item["step"] for item in approved]
    statuses = [{"op": step["op"], "state": "未执行"} for step in steps]
    current = preview(steps)
    if any(plan["issues"] for plan in current):
        raise RuntimeError("；".join(issue for plan in current for issue in plan["issues"]))
    if [item["token"] for item in approved] != [item["token"] for item in current]:
        raise RuntimeError("操作范围或目标身份已变化，请重新预览。")
    if any(step["op"] == "history-stats" for step in steps):
        raise RuntimeError("历史统计只读")
    for index, status in enumerate(statuses):
        old_plan = current[index]
        step = old_plan["step"]
        status["state"] = "执行中"
        _save_status(statuses)
        report(f"正在执行 {step['op']}（{index + 1}/{len(steps)}）")
        started = False
        try:
            plan = old_plan if step["op"] in HISTORY else preview_step(step)
            if plan["issues"]:
                raise RuntimeError("；".join(plan["issues"]))
            if plan["token"] != old_plan["token"]:
                raise RuntimeError("操作范围或目标身份已变化，请重新预览。")
            if step["op"] in HISTORY | {"vacuum"}:
                # Each storage backend owns its write lock and checks its approved signature.
                started = True
                result, code, error = _apply(plan, report)
            else:
                with sessions.session_changes(), quota_exclusion():
                    if _versions_changed(plan):
                        raise RuntimeError("提交前文件身份已变化，请重新预览。")
                    started = True
                    result, code, error = _apply(plan, report)
            status.update(state="部分完成或失败" if code else "已完成", result=result, error=error)
        except ERRORS as exc:
            status.update(state="部分完成或失败" if started else "已阻塞", error=str(exc))
        _save_status(statuses)
        if status["state"] != "已完成":
            break
        if index + 1 < len(steps) and step["op"] in {"sync", "align"}:
            # Refingerprint remaining work immediately after the known change.
            # Each step still compares that plan with one final fresh scan.
            for later in range(index + 1, len(steps)):
                try:
                    fresh = preview_step(steps[later])
                    _after_step(current[later], fresh, plan)
                    current[later] = fresh
                except ERRORS as exc:
                    statuses[later].update(state="已阻塞", error=str(exc))
                    _save_status(statuses)
                    return statuses

    return statuses


def request(
    mode: str, payload: list[dict], *, stop=None, progress=None, allow_quota: bool = False
) -> list[dict]:
    """Isolate CLI stdout and stream safe progress while the backend runs."""
    history: deque[str] = deque(maxlen=30)
    argv = [sys.executable, "-m", __name__, mode]
    if allow_quota:
        argv.append("--allow-quota")

    def read_progress(stream) -> None:
        for line in stream:
            message = line.strip()
            history.append(message)
            if progress is not None and message:
                progress(message)

    read_fd, write_fd = os.pipe()
    with os.fdopen(read_fd, "r") as stream, os.fdopen(write_fd, "w") as writer, subprocess.Popen(
        argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=writer, text=True, start_new_session=True,
    ) as process:
        writer.close()
        reader = threading.Thread(target=read_progress, args=(stream,), daemon=True)
        reader.start()
        data = json.dumps(payload)
        try:
            while True:
                try:
                    output, _ = process.communicate(data, timeout=0.25)
                    break
                except subprocess.TimeoutExpired:
                    data = None
                    if mode == "preview" and stop is not None and stop.is_set():
                        process.terminate()
                        process.communicate()
                        return []
        finally:
            reader.join()
        if process.returncode:
            raise RuntimeError(history[-1] if history else f"维护后端退出 {process.returncode}")
        return json.loads(output)


def main() -> int:
    try:
        mode = sys.argv[1]
        payload = json.load(sys.stdin)
        if mode == "preview":
            result = preview(payload, allow_quota=sys.argv[2:] == ["--allow-quota"])
        elif mode == "execute":
            result = execute(payload, lambda message: print(message, file=sys.stderr, flush=True))
        else:
            raise ValueError(f"未知任务：{mode}")
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except ERRORS as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
