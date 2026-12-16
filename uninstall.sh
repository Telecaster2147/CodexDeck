#!/bin/sh
set -eu
umask 077

for python in python3 python; do
    if command -v "$python" >/dev/null 2>&1 &&
        "$python" -I -c 'import sys; sys.exit(sys.version_info < (3, 10))'; then
        exec "$python" -I -c '
import argparse
import fcntl
import os
import re
import shutil
import sys
from pathlib import Path

parser = argparse.ArgumentParser(
    prog="uninstall.sh", description="Uninstall the user-owned CodexDeck installation."
)
parser.add_argument("--install-root", type=Path, help="installation data directory")
parser.add_argument("--bin-dir", type=Path, help="directory for public command links")
parser.add_argument("--no-color", action="store_true", help="disable installer colors")
parser.add_argument("--lang", choices=("en", "zh"), help="wizard language")
parser.add_argument("--yes", action="store_true", help="run without interactive prompts")
parser.add_argument("--verbose", action="store_true", help="show detailed package output")
action = parser.add_mutually_exclusive_group()
action.add_argument("--disable-wrapper", action="store_true", help="disable Bash takeover")
action.add_argument("--remove-management", action="store_true", help="keep monitor only")
action.add_argument("--purge-config", action="store_true", help="also remove preferences")
args = parser.parse_args()

# These scripts run before the package exists. Ignore invalid XDG values here
# and in any installed helper invoked by the uninstaller.
for key in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
    if key in os.environ and not os.path.isabs(os.environ[key]):
        os.environ.pop(key)

home = Path.home()
default_root = Path(os.environ.get("XDG_DATA_HOME") or home / ".local/share") / "codexdeck"
root = Path(os.path.abspath(args.install_root or os.environ.get("CODEXDECK_INSTALL_ROOT") or default_root))
bin_dir = Path(args.bin_dir or os.environ.get("CODEXDECK_BIN_DIR") or home / ".local/bin").resolve()
codex_home = Path(os.environ.get("CODEX_HOME") or home / ".codex").resolve()
sqlite_home = Path(os.environ.get("CODEX_SQLITE_HOME") or codex_home)
state_home = Path(os.environ.get("XDG_STATE_HOME") or home / ".local/state")
auto_home = Path(os.environ.get("CODEX_AUTO_DIR") or state_home / "codex-auto")
config_home = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
cache_home = Path(os.environ.get("XDG_CACHE_HOME") or home / ".cache")
native_data = {
    path.expanduser().resolve()
    for path in (
        home / ".codex", home / ".multicodex", codex_home, sqlite_home,
        auto_home, home / "bin/.codex-auto", state_home / "codex-sessions",
        state_home / "codex-auto", config_home / "codex-auto",
        cache_home / "codex-auto", cache_home / "codex-sessions",
        home / ".local/state/codex-sessions", home / ".local/state/codex-auto",
        home / ".config/codex-auto",
    )
}


def overlaps(directory, paths):
    return any(
        directory == path or directory in path.parents or path in directory.parents
        for path in paths
    )


reviewed = False


def review_legacy():
    global reviewed
    ci = os.environ.get("CI", "").lower()
    if reviewed or args.yes or ci not in ("", "0", "false", "no", "off"):
        return
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return
    locale = next((os.environ[key] for key in ("LC_ALL", "LC_MESSAGES", "LANG")
                   if os.environ.get(key)), "")
    chinese = (args.lang or locale.lower()[:2]) == "zh"
    if args.lang is None:
        print("\n  Language / 语言")
        print("  1. English   2. 中文")
        choice = input(f"  [{2 if chinese else 1}] ").strip()
        if choice in ("1", "2"):
            chinese = choice == "2"
        elif choice:
            raise ValueError("uninstall cancelled")
    def label(english, translated):
        return translated if chinese else english

    brand = "CodexDeck"
    if (not args.no_color and "NO_COLOR" not in os.environ
            and os.environ.get("TERM") not in (None, "", "dumb")):
        brand = f"\033[1;94m{brand}\033[0m"
    heading = label("Uninstall", "卸载")
    print(f"\n  {brand}  /  {heading}")
    data_label = label("Data", "安装目录")
    print(f"  {data_label}  {root}")
    bin_label = label("Commands", "命令目录")
    print(f"  {bin_label}  {bin_dir}")
    if args.disable_wrapper:
        print(label("  Disable Bash takeover", "  关闭 Bash 接管"))
    elif args.remove_management:
        print(label("  Keep monitor, remove management", "  保留监控版，卸载管理功能"))
    else:
        print(label("  Remove the installed runtime and its command links",
                    "  移除已安装的运行环境和命令链接"))
    if args.purge_config:
        preferences = config_home / "codexdeck/preferences.json"
        print(f"  - {preferences}")
    print(label("  Codex homes, sessions and rotation data are retained",
                "  保留 Codex Home、会话和轮换数据"))
    if input(label("  1. Apply changes  2. Cancel [2] ", "  1. 执行变更  2. 取消 [2] ")).strip() != "1":
        raise ValueError(label("uninstall cancelled", "已取消卸载"))
    reviewed = True


def legacy_uninstall():
    if args.disable_wrapper or args.remove_management:
        print("No management components are installed.")
        return
    config = config_home / "codexdeck"
    if args.purge_config and (
        config.is_symlink() or overlaps(config.resolve(), {root, *native_data})
    ):
        raise ValueError(f"cannot purge preferences at {config}")
    if root.exists() or args.purge_config:
        review_legacy()
    if root.exists():
        fd = os.open(root / ".install.lock", os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            managed_uninstall()
            current = root / "current"
            versions = root / "versions"
            if current.is_symlink():
                target = Path(os.readlink(current))
                if (
                    versions.is_symlink() or target.parent != versions or target.is_symlink()
                    or not re.fullmatch(r"[0-9][a-z0-9.]*-[0-9]{14}-[0-9]+", target.name)
                    or not (target / "pyvenv.cfg").is_file()
                ):
                    raise ValueError(f"{current} does not point to an owned virtual environment")
                command = bin_dir / "codexdeck"
                if (
                    command.is_symlink()
                    and Path(os.readlink(command)) == root / "current/bin/codexdeck"
                ):
                    command.unlink()
                elif os.path.lexists(command):
                    print(f"Kept the changed command entry {command}", file=sys.stderr)
                current.unlink()
                shutil.rmtree(target)
            elif current.exists():
                raise ValueError(f"{current} is not an installer symlink")
        finally:
            os.close(fd)
    if args.purge_config and config.is_dir():
        (config / "preferences.json").unlink(missing_ok=True)
        if not any(config.iterdir()):
            config.rmdir()
    print("CodexDeck was removed.")


def managed_uninstall():
    helper = root / "installer.py"
    if helper.is_symlink():
        raise ValueError(f"{helper} is a symlink")
    if helper.is_file():
        with helper.open("rb") as stream:
            if stream.readline(128) != b"# CodexDeck installer\n":
                raise ValueError(f"{helper} is not an owned installer script")
            supports_wizard = stream.readline(128) == b"# Wizard CLI 1\n"
        if supports_wizard:
            options = sys.argv[1:]
        else:
            review_legacy()
            # Older installed helpers only accept the action and directory arguments.
            options = []
            if args.install_root is not None:
                options.extend(("--install-root", str(args.install_root)))
            if args.bin_dir is not None:
                options.extend(("--bin-dir", str(args.bin_dir)))
            for enabled, flag in (
                (args.disable_wrapper, "--disable-wrapper"),
                (args.remove_management, "--remove-management"),
                (args.purge_config, "--purge-config"),
            ):
                if enabled:
                    options.append(flag)
        os.execv(sys.executable, [sys.executable, "-I", helper, *options])


try:
    if root.is_symlink():
        raise ValueError(f"{root} is a symlink")
    root = root.resolve()
    if root in (Path("/"), home.resolve()) or overlaps(root, native_data):
        raise ValueError(f"select a dedicated CodexDeck installation directory: {root}")
    managed_uninstall()
    legacy_uninstall()
except (OSError, ValueError, EOFError, KeyboardInterrupt) as error:
    detail = str(error) or "uninstall cancelled"
    print(f"codexdeck uninstall: {detail}", file=sys.stderr)
    raise SystemExit(1) from None
' "$@"
    fi
done
printf '%s\n' 'codexdeck uninstall: Python 3.10 or newer is required' >&2
exit 1
