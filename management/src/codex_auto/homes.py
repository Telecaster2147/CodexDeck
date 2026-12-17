"""Local Codex data directories selected by codex-auto."""

from __future__ import annotations

import os
import re
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

from .constants import SESSIONS_MODULE
from .home_archive import archive_home
from .home_config import read_home_preferences, write_home_config
from .home_delete import HomeInventory, inventory, remove_local_items
from .processes import codex_home_in_use

HOME_SETTING = "CODEX_AUTO_HOME"
DEFAULT_HOME = ".codex"
HOME_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}")


SHARED_SKILL_GUIDANCE = """## 共享 Codex 技能

- 新安装或新建的用户技能统一放在 `$HOME/.agents/skills/<skill-name>/`，确保所有 Codex Home 都能发现。
- 使用内置技能安装器时，指定 `--dest "$HOME/.agents/skills"`。创建技能时也将输出目录设为共享目录。
- 更新技能时维护共享目录中的那一份。Codex 内置系统技能和插件由各自的安装机制管理。
"""


def ensure_shared_skill_guidance(home: Path) -> None:
    override = home / "AGENTS.override.md"
    path = override if override.is_file() and override.read_text().strip() else home / "AGENTS.md"
    with path.open("a+", encoding="utf-8") as stream:
        stream.seek(0)
        existing = stream.read()
        if SHARED_SKILL_GUIDANCE.strip() not in existing:
            stream.write(("\n\n" if existing else "") + SHARED_SKILL_GUIDANCE)


def managed_root() -> Path:
    root = Path.home() / ".multicodex"
    if root.is_symlink():
        raise ValueError("~/.multicodex 必须是实际目录")
    return root


def home_path(name: str) -> Path:
    if name == DEFAULT_HOME:
        return (Path.home() / DEFAULT_HOME).resolve()
    if not HOME_NAME.fullmatch(name):
        raise ValueError("Home 名称须以字母或数字开头，最多 48 个字母、数字、下划线或连字符")
    path = managed_root() / name
    if path.is_symlink() or not path.is_dir():
        raise ValueError(f"Home 不是现有的独立目录：{name}")
    return path


def home_label(home: Path) -> str:
    """Display a short name only. Never use this label to select a Home."""
    if home == home_path(DEFAULT_HOME):
        return DEFAULT_HOME
    return home.name or "根目录"


def active_home(settings: dict[str, str]) -> Path:
    override = os.environ.get("CODEX_HOME")
    if override:
        return Path(override).expanduser().resolve()
    return home_path(settings.get(HOME_SETTING, DEFAULT_HOME))


def list_homes() -> list[str]:
    root = managed_root()
    return [DEFAULT_HOME] + (
        sorted(
            path.name
            for path in root.iterdir()
            if HOME_NAME.fullmatch(path.name) and not path.is_symlink() and path.is_dir()
        )
        if root.exists()
        else []
    )


def create_home(name: str, *, align: bool = False, directory: Path | None = None) -> Path:
    if not HOME_NAME.fullmatch(name):
        raise ValueError("Home 名称须以字母或数字开头，最多 48 个字母、数字、下划线或连字符")
    preferences = read_home_preferences(home_path(DEFAULT_HOME))
    root = managed_root()
    root.mkdir(mode=0o700, exist_ok=True)
    path = root / name
    if path.exists() or path.is_symlink():
        raise FileExistsError(f"Home 已存在：{name}")
    source = home_path(DEFAULT_HOME)
    source.mkdir(mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root, prefix=".creating-") as temporary:
        staging = Path(temporary)
        preferences["check_for_update_on_startup"] = False
        preferences["notice"] = {"hide_rate_limit_model_nudge": True}
        write_home_config(staging, preferences)
        ensure_shared_skill_guidance(staging)
        for folder in ("sessions", "archived_sessions"):
            shared = source / folder
            if shared.is_symlink():
                raise ValueError(f"主 Home 的会话根目录须为实际目录：{shared}")
            shared.mkdir(mode=0o700, exist_ok=True)
            (staging / folder).symlink_to(shared, target_is_directory=True)
        if align:
            from codexdeck_management.home_alignment import initialize

            from .cli import parse_wrapper_args, resolve_real_codex

            try:
                options, _, _ = parse_wrapper_args([], directory=directory)
                binary = Path(resolve_real_codex(options["codex_bin"]))
                initialize(staging, source, binary)
            except (ValueError, RuntimeError, OSError, sqlite3.Error, subprocess.SubprocessError, LookupError) as exc:
                raise ValueError(f"自动对齐失败，未创建 Home。可关闭开关后手动对齐。{exc}") from exc
        staging.rename(path)
    if directory is not None:
        from .config_sync import automatic

        automatic(directory)
    return path


def describe_home_inventory(name: str) -> HomeInventory:
    if name == DEFAULT_HOME:
        raise ValueError("默认 Home 不能删除")
    target = home_path(name)
    primary = home_path(DEFAULT_HOME)
    if primary.is_relative_to(target.resolve()) or (primary.exists() and primary.samefile(target)):
        raise ValueError("默认 Home 位于此目录内或指向相同目录，不能删除")
    return inventory(target, primary, SHARED_SKILL_GUIDANCE.encode())


def delete_home(name: str, *, expected: HomeInventory | None = None, retire: bool = False,
                purge: bool = False) -> Path | None:
    plan = describe_home_inventory(name)
    if expected is not None and expected != plan:
        raise ValueError("Home 文件已变化，请重新预览")
    if (purge and retire) or ((purge or retire) and expected is None):
        raise ValueError("请选择一种移除方式并确认清单")
    if plan.protected and not (retire or purge):
        raise ValueError(f"请将以下内容迁移到其他目录，并核对引用后再删除 Home：\n{plan.describe()}")
    target = plan.path
    resolved = target.resolve()
    explicit = os.environ.get("CODEX_HOME")
    if explicit and Path(explicit).expanduser().resolve().is_relative_to(resolved):
        raise ValueError("当前环境的 CODEX_HOME 指向此目录，请取消覆盖后再删除")
    if pid := codex_home_in_use(resolved):
        raise ValueError(f"此 Home 仍由 Codex 使用（PID {pid}），请退出后再删除")
    from codexdeck_management.sessions import managed_session_homes, session_roots

    for peer in managed_session_homes():
        if peer != resolved and any(root.is_relative_to(resolved) for root in session_roots(peer)):
            raise ValueError("其他 Home 依赖此目录中的会话，请先同步")
    if retire:
        return archive_home(target, plan.identity)
    if purge:
        for item in plan.items:
            if item.name in ("sessions", "archived_sessions") and item.action == "keep":
                raise ValueError("存在独立会话，请先同步或选择归档")
            if item.name.startswith((".session-sync-backup-", ".codex-sessions-delete")):
                raise ValueError("存在迁移备份或删除记录，请先核对移出或选择归档")
            if item.name.startswith(("thread_history_", "state_", "goals_")) and item.action == "keep":
                raise ValueError("存在无法核实的历史库，请先核对或归档")
    if any(item.action == "history" for item in plan.items):
        try:
            result = subprocess.run(
                [sys.executable, "-m", SESSIONS_MODULE, "--codex-home", str(target), "preserve-home"],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=180,
            )
        except subprocess.TimeoutExpired as error:
            raise ValueError("保护会话历史超时，已取消删除") from error
        if result.returncode:
            raise ValueError((result.stderr or "").strip() or "未能保护会话历史，已取消删除")
        refreshed = describe_home_inventory(name)
        if plan.identity != refreshed.identity or plan.stable_items != refreshed.stable_items:
            raise ValueError("保护历史期间 Home 文件已变化，请重新预览")
        plan = refreshed
    if codex_home_in_use(resolved):
        raise ValueError("此 Home 已重新启用，已取消删除")
    remove_local_items(plan, purge=purge)
    return None
