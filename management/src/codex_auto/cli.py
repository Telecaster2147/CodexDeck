"""CLI options for Codex Home rotation."""

from __future__ import annotations

import fcntl
import json
import os
import re
import sys
from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from codexdeck.xdg import private_directory

from .constants import (
    AUTO_DIR,
    NON_INTERACTIVE_SUBCOMMANDS,
    PASSTHROUGH_FLAGS,
    VALUE_OPTIONS,
    VERSION,
    config_directory,
)
from .storage import write_auto_config

ALIGN_NEW_HOME = "CODEX_AUTO_ALIGN_NEW_HOME"


def align_new_home(directory: Path | None = None) -> bool:
    return load_settings(directory).get(ALIGN_NEW_HOME) == "1"


def set_new_home_alignment(directory: Path, enabled: bool) -> None:
    with edit_settings(directory) as settings:
        settings[ALIGN_NEW_HOME] = "1" if enabled else "0"


def print_help() -> None:
    print(f"""codex-auto v{VERSION} — 按 Home 轮换 Codex
用法:
  codex-auto [wrapper 选项] [Codex 参数...]
  codex-auto --auto-config | -ac
  codex-auto use                 直接打开 Home 选择
  codex-auto list                列出所有 Home 和本地额度状态
  codex-auto quota               刷新所有 Home 的额度，后台唤醒符合条件的 Home
  codex-a dedup-installs         预览各 Home 的安装文件去重；加 -e 执行
  codex-a config-sync            预览各 Home 的配置同步；加 -e 执行
  codex-a session-sync [status|on|off|check]  查看、开关或执行共享会话索引同步
  codex-auto home-path           输出当前 Home 的绝对路径
  codex-auto show [--versions]    查看配置，可选诊断本地版本差异
  codex-auto --watch | -w
选项:
  --auto-account-switch / --auto-no-account-switch
                          开启或关闭本次自动轮换
  --auto-home <名称>            本次从指定 Home 启动，优先于 CODEX_HOME
  --auto-home-group <名称>   本次使用指定 Home 组
  --auto-codex-bin <路径>    指定原生 Codex
  --auto-help
  --auto-codex-help
-ac 第 1 项开关自动轮换，第 2 项选择组，第 3 项编辑组，第 4 项清除额度标记，第 5 项查看配置，第 6 项管理 Home，第 7 项切换新建时自动对齐，第 8 项切换自动会话同步，第 9 项恢复策略。
默认 ~/.codex。显式 CODEX_HOME 优先。
只有已选轮换组且当前 Home 在组内时才自动轮换。
CODEX_AUTO_ACCOUNT_SWITCH、CODEX_AUTO_HOME_GROUP 可覆盖保存值。
CODEX_NO_AUTO_SWITCH=1 跳过自动轮换。
配置目录 {config_directory(AUTO_DIR)}
状态目录 {AUTO_DIR}
""")


_SettingsVersion = tuple[Path, int, int, int, int, int]


@dataclass(frozen=True)
class DefaultHomeSnapshot:
    name: str | None
    _directory: Path
    _version: _SettingsVersion | None


def _read_settings(directory: Path) -> tuple[dict[str, str], _SettingsVersion | None]:
    # A pre-XDG settings file is a read-only fallback until the first explicit save.
    for root in dict.fromkeys((config_directory(directory), directory)):
        path = root / "settings.json"
        try:
            with path.open("rb") as file:
                settings = json.load(file)
                info = os.fstat(file.fileno())
            break
        except FileNotFoundError:
            continue
    else:
        return {}, None
    if not isinstance(settings, dict) or any(
        not isinstance(key, str) or not key.startswith("CODEX_AUTO_") or not isinstance(value, str)
        for key, value in settings.items()
    ):
        raise ValueError("settings.json 应为 CODEX_AUTO_* 到字符串的映射")
    # Capture identity from the same open file. Atomic saves replace it even for A → B → A.
    version = (path, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    return settings, version


def load_settings(directory: Path | None = None) -> dict[str, str]:
    settings, _ = _read_settings(AUTO_DIR if directory is None else directory)
    return settings


def load_default_home(directory: Path) -> DefaultHomeSnapshot:
    """Read the explicitly saved default and the version used for writeback."""
    from .homes import HOME_SETTING

    settings, version = _read_settings(directory)
    return DefaultHomeSnapshot(settings.get(HOME_SETTING), directory, version)


@contextmanager
def _edit_settings(
    directory: Path, *, guard_group: bool = False, reselect_default: str | None = None,
) -> Generator[tuple[dict[str, str], _SettingsVersion | None], None, None]:
    from .homes import HOME_SETTING

    private_directory(directory)
    with (directory / "settings.lock").open("a") as lock, ExitStack() as guards:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if guard_group:
            from .rotation import rotation_lock

            # Same lock order as F2. Keep the group stable through the atomic replace.
            guards.enter_context(rotation_lock(directory, shared=True))
        settings, version = _read_settings(directory)
        original = settings.copy()
        yield settings, version
        # Explicitly choosing the same Home also supersedes an in-flight handoff.
        if settings != original or (
            reselect_default is not None and settings.get(HOME_SETTING) == reselect_default
        ):
            write_auto_config(config_directory(directory) / "settings.json", settings)
            if load_settings(directory) != settings:
                raise OSError("Auto 设置保存后校验失败")


@contextmanager
def edit_settings(
    directory: Path, *, reselect_default: str | None = None,
) -> Generator[dict[str, str], None, None]:
    with _edit_settings(directory, reselect_default=reselect_default) as (settings, _):
        yield settings


def save_rotated_default(
    directory: Path, snapshot: DefaultHomeSnapshot, *, source: str, target: str, group: str | None = None,
) -> bool:
    """Save a successful rotation only while the observed default is current."""
    from .homes import HOME_SETTING
    from .rotation import RotationState

    if (
        directory != snapshot._directory
        or snapshot.name not in (None, source)
        or snapshot.name == target
    ):
        return False
    with _edit_settings(directory, guard_group=group is not None) as (settings, version):
        if version != snapshot._version or settings.get(HOME_SETTING) != snapshot.name:
            return False
        if group is not None:
            members = RotationState(directory).groups.get(group, [])
            if target not in members or (snapshot.name is not None and snapshot.name not in members):
                return False
        settings[HOME_SETTING] = target
    return True


def _env_bool(name: str, default: bool, settings: dict[str, str]) -> bool:
    raw = os.environ.get(name, settings.get(name))
    if raw is None or not raw.strip():
        return default
    val = raw.strip().lower()
    if val in {"0", "false", "no", "off"}:
        return False
    if val in {"1", "true", "yes", "on"}:
        return True
    return default


def parse_wrapper_args(
    argv: list[str], *, directory: Path | None = None,
) -> tuple[dict[str, Any], list[str], bool]:
    settings = load_settings(directory)
    cfg: dict[str, Any] = {
        "account_switch": _env_bool("CODEX_AUTO_ACCOUNT_SWITCH", True, settings),
        "home_group": os.environ.get("CODEX_AUTO_HOME_GROUP"),
        "codex_bin": os.environ.get("CODEX_AUTO_BIN", settings.get("CODEX_AUTO_BIN")) or None,
    }
    value_options = {
        "--auto-home": "home",
        "--auto-home-group": "home_group",
        "--auto-codex-bin": "codex_bin",
    }
    remaining = []
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--":
            remaining.extend(argv[i:])
            break
        if arg == "--auto-help":
            return cfg, [], True
        if arg in {"--auto-account-switch", "--auto-no-account-switch"}:
            cfg["account_switch"] = arg == "--auto-account-switch"
        elif arg.partition("=")[0] in value_options:
            option, separator, value = arg.partition("=")
            if not separator:
                i += 1
                if i == len(argv):
                    raise ValueError(f"选项 {option} 缺少参数值")
                value = argv[i]
            if not value.strip():
                raise ValueError(f"选项 {option} 不能为空")
            cfg[value_options[option]] = value
        elif arg.startswith("--auto-"):
            raise ValueError(f"不支持的选项 {arg}，请查看 --auto-help")
        else:
            remaining.append(arg)
        i += 1
    return cfg, remaining, False


_WRAPPER_NAMES = frozenset({
    "codex-auto", "codex-a", "codex-r", "codexdeck",
})
_WRAPPER_SCRIPT = re.compile(
    rb"\b(?:codex_auto|CODEXDECK_MANAGED|CODEXDECK_WRAPPER)\b"
    rb"|(?<![\w-])codex-(?:auto|a|r)(?:-[\w-]+)?(?![\w-])"
)


def _native_candidate(candidate: Path) -> bool:
    try:
        source = candidate
        seen = set()
        while source.is_symlink():
            if len(seen) >= 40 or source in seen or source.name in _WRAPPER_NAMES:
                return False
            seen.add(source)
            source = source.parent / source.readlink()
        if source.name in _WRAPPER_NAMES or not source.is_file() or not os.access(source, os.X_OK):
            return False
        resolved = source.resolve()
        if resolved.name in _WRAPPER_NAMES:
            return False
        with resolved.open("rb") as stream:
            header = stream.read(8192)
        return header.startswith(b"\x7fELF") or (
            header.startswith(b"#!") and _WRAPPER_SCRIPT.search(header) is None
        )
    except (OSError, RuntimeError):
        return False


def resolve_real_codex(explicit: str | None = None) -> str:
    """Find the native CLI in PATH or use an explicitly configured executable."""
    if explicit:
        path = Path(explicit).expanduser().absolute()
        if _native_candidate(path):
            return str(path)
        raise FileNotFoundError(f"指定的原生 Codex 不存在、不可执行或指向接管入口：{explicit}")
    for directory in os.get_exec_path():
        candidate = (Path(directory) / "codex").absolute()
        if _native_candidate(candidate):
            return str(candidate)
    raise FileNotFoundError(
        "未能在 PATH 中找到真实的 codex 可执行文件（可用 --auto-codex-bin 指定）。"
    )


def split_codex_args(args: list[str]) -> tuple[list[tuple[str, ...]], list[str]]:
    """Split `codex` CLI args into option groups and positional tokens."""
    opts: list[tuple[str, ...]] = []
    positionals: list[str] = []
    i = 0
    seen_double_dash = False
    while i < len(args):
        tok = args[i]
        if seen_double_dash:
            positionals.append(tok)
            i += 1
            continue
        if tok == "--":
            seen_double_dash = True
            i += 1
            continue
        if tok in VALUE_OPTIONS:
            if i + 1 < len(args):
                opts.append((tok, args[i + 1]))
                i += 2
            else:
                opts.append((tok,))
                i += 1
            continue
        if tok.startswith("-") and tok != "-":
            opts.append((tok,))
            i += 1
            continue
        positionals.append(tok)
        i += 1
    return opts, positionals


def should_wrap(codex_args: list[str]) -> bool:
    """Identify local interactive runs where we can observe quota on exit."""
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        return False

    opts, positionals = split_codex_args(codex_args)
    for grp in opts:
        head = grp[0]
        if head in {"--no-daemon", "--cloud"} | PASSTHROUGH_FLAGS or head.startswith("--remote="):
            return False

    if positionals and positionals[0] in NON_INTERACTIVE_SUBCOMMANDS:
        return False

    return True


def resume_picker_args(args: list[str]) -> bool:
    """Return whether `resume` selects a session without an explicit ID."""
    _, positionals = split_codex_args(args)
    if not positionals or positionals[0] != "resume":
        return False
    # No explicit session ID means the picker (including --last).
    return len(positionals) == 1


def normalize_resume_args(args: list[str]) -> list[str]:
    """Make the native picker search every workspace unless explicitly scoped."""
    if not resume_picker_args(args) or "--all" in args:
        return list(args)
    index = 0
    while index < len(args):
        if args[index] in VALUE_OPTIONS:
            index += 2
        elif args[index] == "resume":
            return [*args[: index + 1], "--all", *args[index + 1 :]]
        else:
            index += 1
    return list(args)
