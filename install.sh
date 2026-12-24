#!/bin/sh
set -eu
umask 077

# Keep the installer self-contained for users who download just install.sh.
runtime=$(cat <<'PYTHON'
from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import re
import secrets
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit


MONITOR = ("codexdeck",)
FULL = MONITOR + ("codex-a", "codex-auto", "codex-s", "codex-sessions", "codex-clean", "codex-r")
PROFILE_FILE = "install-profile.json"
WRAPPER_FLAG = "wrapper-enabled"
TOOL_FILE = "installer.py"
BEGIN = b"# >>> CodexDeck managed wrapper >>>"
END = b"# <<< CodexDeck managed wrapper <<<"
INTERRUPTS = (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)
VERSION_PATTERN = r"[0-9]+(?:\.[0-9]+)*(?:(?:a|b|rc|\.post|\.dev)[0-9]+)*"
MANAGED_TARGET = re.compile(
    rf"{VERSION_PATTERN}-(?:[a-f0-9]{{12}}|[0-9]{{14}}-[0-9]+)"
)
# These scripts run before the package exists. Ignore invalid XDG values here
# and in any installed helper invoked by the uninstaller.
for key in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
    if key in os.environ and not os.path.isabs(os.environ[key]):
        os.environ.pop(key)

HOME = Path.home()
DEFAULT_ROOT = Path(os.environ.get("XDG_DATA_HOME") or HOME / ".local/share") / "codexdeck"
DEFAULT_BIN = HOME / ".local/bin"
BASHRC = HOME / ".bashrc"
STATE_HOME = Path(os.environ.get("XDG_STATE_HOME") or HOME / ".local/state")
CONFIG_HOME = Path(os.environ.get("XDG_CONFIG_HOME") or HOME / ".config")
CACHE_HOME = Path(os.environ.get("XDG_CACHE_HOME") or HOME / ".cache")


def native_data_paths():
    codex_home = Path(os.environ.get("CODEX_HOME") or HOME / ".codex")
    sqlite_home = Path(os.environ.get("CODEX_SQLITE_HOME") or codex_home)
    auto_home = Path(os.environ.get("CODEX_AUTO_DIR") or STATE_HOME / "codex-auto")
    return {
        path.expanduser().resolve()
        for path in (
            HOME / ".codex", HOME / ".multicodex", codex_home, sqlite_home,
            auto_home, HOME / "bin/.codex-auto", STATE_HOME / "codex-sessions",
            STATE_HOME / "codex-auto", CONFIG_HOME / "codex-auto",
            CACHE_HOME / "codex-auto", CACHE_HOME / "codex-sessions",
            HOME / ".local/state/codex-sessions", HOME / ".local/state/codex-auto",
            HOME / ".config/codex-auto",
        )
    }


def overlaps(directory, paths):
    return any(
        directory == path or directory in path.parents or path in directory.parents
        for path in paths
    )


class InstallError(Exception):
    pass


def terminal_text(value):
    return "".join(char if char.isprintable() else ascii(char)[1:-1] for char in str(value))


def warn(message):
    print(f"  [!] {terminal_text(message)}", file=sys.stderr)


class WizardCancelled(InstallError):
    pass


class Wizard:
    def __init__(self, mode, args):
        self.mode = mode
        ci = os.environ.get("CI", "").lower()
        self.interactive = (
            sys.stdin.isatty() and sys.stdout.isatty()
            and not args.yes and ci in ("", "0", "false", "no", "off")
        )
        self.color = (
            sys.stdout.isatty() and os.environ.get("TERM") not in (None, "", "dumb")
            and "NO_COLOR" not in os.environ and not args.no_color
        )
        locale = next((os.environ[key] for key in ("LC_ALL", "LC_MESSAGES", "LANG")
                       if os.environ.get(key)), "")
        self.chinese = (args.lang or locale.lower()[:2]) == "zh"
        self.lang = args.lang
        self.verbose = args.verbose
        self.log_path = None
        self.failure_hint = None

    def open_log(self, root):
        output = tempfile.NamedTemporaryFile(
            mode="wb", prefix=f"{self.mode}-", suffix=".log", dir=root, delete=False
        )
        self.log_path = Path(output.name)
        return output

    def show_log(self, stream):
        if self.log_path:
            label = self.label("Details log", "详细日志")
            print(f"  {label}  {terminal_text(self.log_path)}", file=stream)

    @contextlib.contextmanager
    def stage(self, number, total, title, hint=None):
        counter = self.blue(f"[{number}/{total}]")
        print(f"\n  {counter} {title}", flush=True)
        started = time.monotonic()
        try:
            yield
        except BaseException:
            self.failure_hint = hint
            elapsed = time.monotonic() - started
            failed = self.paint(self.label("Failed", "失败"), "91")
            print(f"  {failed}  {elapsed:.2f}s", file=sys.stderr, flush=True)
            raise
        else:
            elapsed = time.monotonic() - started
            done = self.label("Done", "完成")
            meter = ""
            if self.color:
                done = self.paint(f"✓ {done}", "92")
                width, _ = shutil.get_terminal_size()
                if width >= 36 and total > 1:
                    meter = "  " + self.blue("━" * (number * 2)) + "─" * ((total - number) * 2)
            print(f"  {done}  {elapsed:.2f}s{meter}", flush=True)

    def label(self, english, chinese):
        return chinese if self.chinese else english

    def paint(self, text, style):
        return f"\033[{style}m{text}\033[0m" if self.color else text

    def blue(self, text):
        return self.paint(text, "1;94")

    def field(self, english, chinese, value):
        label = self.blue(self.label(english, chinese))
        print(f"  {label}  {terminal_text(value)}", flush=True)

    def start(self):
        if not self.interactive:
            return
        brand = self.paint(" CodexDeck ", "1;44;97") if self.color else "CodexDeck"
        width, _ = shutil.get_terminal_size()
        if self.color and width >= 60:
            print()
            for line in (
                "█▀▀ █▀█ █▀▄ █▀▀ ▀▄▀  █▀▄ █▀▀ █▀▀ █▄▀",
                "█▄▄ █▄█ █▄▀ ██▄ █ █  █▄▀ ██▄ █▄▄ █ █",
            ):
                print(f"  {self.blue(line)}")
        else:
            print(f"\n  {brand}", flush=True)
        if self.lang is None:
            selection = choose(self.blue("Language / 语言"), ("English", "中文"),
                               int(self.chinese), chinese=self.chinese, accent=self.blue)
            if selection is None:
                self.cancel()
            self.chinese = selection == 1
        heading = self.label("Setup", "安装") if self.mode == "install" else self.label(
            "Uninstall", "卸载"
        )
        if self.color and width >= 32:
            print(f"  {self.blue('━' * min(width - 4, 48))}")
        print(f"  {brand}  {self.blue(heading)}" if self.color and width >= 60
              else f"  {self.blue(heading)}", flush=True)
        if self.mode == "install":
            print(self.label("  See your Codex sessions in one terminal.",
                             "  在一个终端里查看所有 Codex 会话。"))

    def menu(self, english, chinese, choices, default=0):
        return choose(
            self.blue(self.label(english, chinese)),
            tuple(self.label(*option) for option in choices),
            default, chinese=self.chinese, accent=self.blue,
        )

    def cancel(self):
        raise WizardCancelled(self.label(
            f"{self.mode} cancelled", "已取消安装" if self.mode == "install" else "已取消卸载"
        ))


def parse_args(mode, argv):
    description = (
        "Install CodexDeck into an isolated user-owned virtual environment."
        if mode == "install" else "Uninstall the user-owned CodexDeck installation."
    )
    parser = argparse.ArgumentParser(prog=f"{mode}.sh", description=description)
    parser.add_argument("--install-root", type=Path, help="installation data directory")
    parser.add_argument("--bin-dir", type=Path, help="directory for public command links")
    parser.add_argument("--no-color", action="store_true", help="disable installer colors")
    parser.add_argument("--lang", choices=("en", "zh"), help="wizard language")
    parser.add_argument("--yes", action="store_true", help="run without interactive prompts")
    parser.add_argument("--verbose", action="store_true", help="show detailed package output")
    if mode == "install":
        parser.add_argument("--version", default=os.environ.get("CODEXDECK_VERSION"))
        parser.add_argument("--profile", choices=("monitor", "full"), help="installation profile")
        parser.add_argument("--wrap-codex", choices=("yes", "no"), help="interactive Bash takeover")
        parser.add_argument("--wheel", help="monitor wheel path or URL")
        parser.add_argument("--checksum", help="monitor SHA-256 path or URL")
        parser.add_argument("--management-wheel", help="matching management wheel path or URL")
        parser.add_argument("--management-checksum", help="management SHA-256 path or URL")
        parser.add_argument("--wheelhouse", type=Path, help="additional local dependency wheels")
        parser.add_argument("--no-index", action="store_true", help="resolve dependencies offline")
    else:
        action = parser.add_mutually_exclusive_group()
        action.add_argument("--disable-wrapper", action="store_true", help="disable Bash takeover")
        action.add_argument("--remove-management", action="store_true", help="keep monitor only")
        action.add_argument("--purge-config", action="store_true", help="also remove preferences")
    return parser.parse_args(argv)


@dataclass(frozen=True)
class Profile:
    version: str
    profile: str
    wrap_codex: bool
    bin_dir: str
    bashrc: str | None = None
    bashrc_created: bool = False

    @property
    def commands(self):
        return FULL if self.profile == "full" else MONITOR

    def encode(self):
        return (json.dumps(asdict(self), indent=2) + "\n").encode()


def safe_root(path):
    root = Path(os.path.abspath(path))
    if root.is_symlink():
        raise InstallError(f"{root} is a symlink")
    root = root.resolve()
    if root in (Path("/"), HOME.resolve()) or overlaps(root, native_data_paths()):
        raise InstallError(f"select a dedicated CodexDeck installation directory: {root}")
    return root


@contextlib.contextmanager
def install_lock(root):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(root / ".install.lock", os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def read_profile(root, default_bin):
    current = root / "current"
    versions = root / "versions"
    if versions.is_symlink():
        raise InstallError(f"{versions} is a symlink")
    if not current.is_symlink():
        if current.exists():
            raise InstallError(f"{current} is not an installer symlink")
        return None, None
    target = Path(os.readlink(current))
    if (
        target.parent != versions or not MANAGED_TARGET.fullmatch(target.name)
        or target.is_symlink() or not target.is_dir() or not (target / "pyvenv.cfg").is_file()
    ):
        raise InstallError(f"{current} does not point to an owned virtual environment")
    profile_file = target / PROFILE_FILE
    if profile_file.is_symlink():
        raise InstallError(f"{profile_file} is a symlink")
    if not profile_file.exists():
        if not re.search(r"-[0-9]{14}-[0-9]+$", target.name):
            raise InstallError(f"missing installation profile: {profile_file}")
        version = target.name.split("-", 1)[0]
        return target, Profile(version, "monitor", False, str(default_bin))
    if not profile_file.is_file():
        raise InstallError(f"{profile_file} is not a regular file")
    try:
        profile = Profile(**json.loads(profile_file.read_bytes()))
        if (
            not isinstance(profile.version, str) or not target.name.startswith(profile.version + "-")
            or profile.profile not in ("monitor", "full")
            or type(profile.wrap_codex) is not bool
            or type(profile.bashrc_created) is not bool
            or not Path(profile.bin_dir).is_absolute()
            or (profile.wrap_codex and (profile.profile != "full" or profile.bashrc is None))
            or (profile.bashrc is not None and (
                Path(profile.bashrc) != BASHRC
            ))
        ):
            raise ValueError("invalid installation profile")
    except (TypeError, ValueError) as error:
        raise InstallError(f"cannot read {profile_file}: {error}") from error
    return target, profile


@dataclass(frozen=True)
class Entry:
    kind: str
    data: bytes | str
    mode: int = 0


def snapshot(path):
    if path.is_symlink():
        return Entry("link", os.readlink(path))
    try:
        mode = path.stat().st_mode
    except FileNotFoundError:
        return None
    if stat.S_ISREG(mode):
        return Entry("file", path.read_bytes(), stat.S_IMODE(mode))
    return Entry("other", "")


def set_entry(path, entry, before):
    if entry is None:
        path.unlink()
        return
    if entry.kind == "link" and before is None:
        path.symlink_to(entry.data)
        return
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(6)}")
    try:
        if entry.kind == "link":
            temporary.symlink_to(entry.data)
        else:
            with temporary.open("xb") as output:
                output.write(entry.data)
            temporary.chmod(entry.mode)
        if before is None:
            os.link(temporary, path, follow_symlinks=False)
        else:
            os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


@contextlib.contextmanager
def apply_changes(changes):
    applied = []
    try:
        for path, before, after in changes:
            if before == after:
                continue
            if snapshot(path) != before:
                raise InstallError(f"{path} changed during installation")
            previous_mask = signal.pthread_sigmask(signal.SIG_BLOCK, INTERRUPTS)
            try:
                set_entry(path, after, before)
                applied.append((path, after, before))
            finally:
                signal.pthread_sigmask(signal.SIG_SETMASK, previous_mask)
        yield
    except BaseException:
        for path, installed, before in reversed(applied):
            try:
                if snapshot(path) == installed:
                    set_entry(path, before, installed)
                else:
                    warn(f"left a concurrently edited file in place: {path}")
            except OSError as error:
                warn(f"could not restore {path}: {error}")
        raise


def is_equivalent_link(entry, expected):
    return (
        entry is not None and entry.kind == "link"
        and Path(entry.data) == Path(expected.data)
    )


def launcher(root, name):
    return Entry("link", str(root / "current/bin" / name))


def choice_key(fd):
    import select

    key = os.read(fd, 1)
    if key != b"\x1b":
        return key
    if not select.select([fd], [], [], 0.15)[0]:
        return b"\x1b"
    key += os.read(fd, 1)
    if key in (b"\x1b[", b"\x1bO") and select.select([fd], [], [], 0.15)[0]:
        key += os.read(fd, 1)
    return key


def cell_width(text):
    return sum(
        2 if unicodedata.east_asian_width(char) in ("W", "F") else 1
        for char in text if not unicodedata.combining(char)
    )


def choose(title, choices, default, *, chinese, accent):
    import termios
    import tty

    selected = default
    fd = sys.stdin.fileno()
    original = termios.tcgetattr(fd)
    # Never move up across wrapped rows.
    required = 7 + max(map(cell_width, choices))

    def fits():
        width, height = os.get_terminal_size(sys.stdout.fileno())
        return width > required and height >= 2

    def markers():
        mark = accent(">")
        return (mark, " ") if selected == 0 else (" ", mark)

    inline = os.environ.get("TERM", "dumb") not in ("", "dumb") and fits()
    prompt = "选择" if chinese else "Select"
    controls = ("↑/↓ · 回车 · 1/2 · Esc 返回 · Q 取消" if chinese
                else "↑/↓ · Enter · 1/2 · Esc back · Q cancel")
    try:
        tty.setcbreak(fd)
        print(f"\n  {title}\n  {controls}")
        first, second = markers() if inline else (" ", " ")
        print(f"  {first} 1. {choices[0]}")
        print(f"  {second} 2. {choices[1]}", end="\r" if inline else "\n", flush=True)
        if not inline:
            print(f"{prompt} > {selected + 1}", end="", flush=True)
        while True:
            key = choice_key(fd)
            if key in (b"", b"q", b"Q", b"\x04"):
                raise WizardCancelled("已取消" if chinese else "operation cancelled")
            if key == b"\x1b":
                return None
            if key in (b"\r", b"\n"):
                return selected
            if key in (b"\x1b[A", b"\x1b[B", b"\x1bOA", b"\x1bOB"):
                selected = 1 - selected
            elif key in (b"1", b"2"):
                selected = int(key) - 1
            else:
                continue

            if inline and not fits():
                inline = False
                print()
            if inline:
                # Stay on the second line and replace just the two marker cells.
                first, second = markers()
                update = f"\r\x1b[1A  {first}\r\x1b[1B  {second}\r"
            else:
                update = f"\r{prompt} > {selected + 1}"
            print(update, end="", flush=True)
            if key in (b"1", b"2"):
                return selected
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, original)
        print(flush=True)


PROFILE_CHOICES = (("Monitor", "基础监控版"), ("Full Edition", "完整版"))
PROFILE_MENU_CHOICES = (
    ("Monitor", "基础监控版"),
    ("Full Edition (Recommended)", "完整版（推荐）"),
)
WRAPPER_CHOICES = (
    ("Keep native codex", "保留原生 codex"),
    ("Enable Bash takeover", "启用 Bash 接管"),
)


def has_full_python():
    if sys.version_info >= (3, 11):
        return True
    return any(shutil.which(f"python3.{minor}") for minor in range(11, 16))


def render_profile_comparison(wizard):
    width, _ = shutil.get_terminal_size((80, 24))
    title = wizard.blue(wizard.label("Edition comparison", "版本功能对比"))
    rec = wizard.paint(wizard.label("(Recommended)", "（推荐）"), "1;92")
    mon = wizard.blue(wizard.label("1. Monitor", "1. 基础监控版"))
    full = wizard.blue(wizard.label("2. Full Edition", "2. 完整版"))
    print(f"\n  {title}")
    if width >= 20:
        print(f"  {'─' * min(width - 4, 50)}")
    if wizard.chinese:
        lines = (
            "  两个版本均包含",
            "    · F1 只读实时监控（codexdeck）、doctor 诊断与 JSON/NDJSON/导出",
            "    · 不修改原生 codex、~/.codex 或运行中的会话",
            "",
            f"  {mon}（Python 3.10+）",
            "    · 仅安装独立只读监控（codexdeck），轻量无管理依赖",
            "",
            f"  {full} {rec}（Python 3.11+ · 启动/续接需原生 codex CLI）",
            "    · 包含基础监控版全部功能，并新增 F2–F4 面板与轻量命令：",
            "    · F2 Home 与轮换 — 多 Home 切换、5h/周额度与唤醒、自动轮换",
            "    · F3 会话库      — 跨 Home 检索、子代理树与 24h 空会话隔离",
            "    · F4 系统维护    — 预览先行清理、daemon 停止与全 Home 配置同步",
            "    · 命令：codex-auto, codex-a, codex-s, codex-sessions, codex-clean, codex-r",
            "    · 可选 Bash 接管（默认关闭，下一步单独选择）",
        )
    else:
        lines = (
            "  Shared by both editions",
            "    · F1 read-only live monitor (codexdeck), doctor & JSON/NDJSON/export",
            "    · Never modifies native codex, ~/.codex, or running sessions",
            "",
            f"  {mon}  (Python 3.10+)",
            "    · Standalone read-only monitor only (codexdeck)",
            "",
            f"  {full} {rec}  (Python 3.11+ · codex CLI to launch/resume)",
            "    · All Monitor features, plus F2–F4 management & lightweight CLI:",
            "    · F2 Homes & Rotation — switching, 5h/weekly quotas, wake & auto-rotation",
            "    · F3 Session Library  — search, subagent trees & 24h empty-session cleanup",
            "    · F4 Maintenance      — preview-first cleanup, daemons & all-Home config sync",
            "    · CLI: codex-auto, codex-a, codex-s, codex-sessions, codex-clean, codex-r",
            "    · Optional Bash wrapper for interactive codex (off by default, next step)",
        )
    print("\n".join(lines), flush=True)


def configure_install(root, args, previous, default_bin, wizard):
    if args.profile is not None:
        profile = args.profile
    elif previous is not None:
        profile = previous.profile
    elif wizard.interactive and has_full_python():
        profile = "full"
    else:
        profile = "monitor"
    wrap = args.wrap_codex or ("yes" if previous and previous.wrap_codex else "no")
    pages = []
    if wizard.interactive and args.profile is None:
        pages.append("profile")
    if wizard.interactive and args.wrap_codex is None:
        wrap = "no"
        pages.append("wrapper")
    pages.append("review")
    page = 0
    while True:
        screen = pages[page]
        if screen == "profile":
            render_profile_comparison(wizard)
            choice = wizard.menu("Installation profile", "选择安装类型", PROFILE_MENU_CHOICES,
                                 int(profile == "full"))
            if choice is not None:
                profile = ("monitor", "full")[choice]
        elif screen == "wrapper" and profile != "full":
            page += 1
            continue
        elif screen == "wrapper":
            print(wizard.label(
                "  codex-auto stays available either way. Takeover adds a function to ~/.bashrc.",
                "  两种选择均可运行 codex-auto。接管会在 ~/.bashrc 中加入函数。",
            ))
            choice = wizard.menu("Bash integration", "交互式 Bash 接管", WRAPPER_CHOICES,
                                 int(wrap == "yes"))
            if choice is not None:
                wrap = ("no", "yes")[choice]
        else:
            selected_wrap = wrap if profile == "full" else args.wrap_codex
            plan = install_plan(root, args, previous, default_bin, profile, selected_wrap, wizard)
            if not wizard.interactive:
                return plan
            choice = wizard.menu(
                "Review changes", "确认安装", (("Install now", "立即安装"), ("Cancel", "取消")),
                default=1,
            )
            if choice == 0:
                return plan
            if choice == 1:
                wizard.cancel()
            if page > 0 and pages[page - 1] == "wrapper" and profile != "full":
                page -= 1
        if choice is None and page == 0:
            wizard.cancel()
        page += -1 if choice is None else 1


def wrapper_block(root):
    gate = shlex.quote(str(root / "current" / WRAPPER_FLAG))
    command = shlex.quote(str(root / "current/bin/codex-auto"))
    lines = [
        "", BEGIN.decode(),
        'if [[ $- == *i* ]] && ! alias codex >/dev/null 2>&1 && ! declare -F codex >/dev/null; then',
        "    function codex {",
        f"        if [[ -e {gate} && -x {command} ]]; then",
        '            if [[ ${1-} == resume && ${2-} == --shared ]]; then',
        '                shift 2',
        '                set -- resume --all "$@"',
        '            fi',
        f'            {command} "$@"',
        "        else",
        '            command codex "$@"',
        "        fi",
        "    }",
        "fi",
        END.decode(),
        "",
    ]
    return "\n".join(lines).encode()


def wrapper_change(root, previous, profile, *, removing=False):
    if not profile.wrap_codex and not (previous and previous.wrap_codex):
        return profile, []
    path = Path(previous.bashrc) if previous and previous.bashrc else BASHRC
    block = wrapper_block(root)
    existing = snapshot(path)
    if existing is not None and existing.kind != "file":
        message = f"{path} is not a regular file; review the CodexDeck wrapper manually"
        if removing:
            warn(message)
            return profile, []
        raise InstallError(message)
    content = existing.data if existing else b""
    clean = content.replace(block, b"", 1)
    edited = BEGIN in clean or END in clean
    if edited:
        message = f"the CodexDeck block in {path} was edited; review it manually"
        if removing:
            warn(message)
            return profile, []
        raise InstallError(message)
    if profile.wrap_codex:
        if Path(os.environ.get("SHELL") or "/bin/bash").name != "bash" or not shutil.which("bash"):
            raise InstallError("--wrap-codex yes requires Bash")
        bashrc_conflict = re.search(
            rb"""(?m)(?:^|[;\n])\s*(?:alias\s+['"]?codex\s*=|"""
            rb"function\s+codex(?:\s|\()|codex\s*\(\s*\))",
            clean,
        )
        if bashrc_conflict or "BASH_FUNC_codex%%" in os.environ:
            raise InstallError(f"existing codex alias or function in Bash; review {path}")
        created = (
            previous.bashrc_created if previous and previous.wrap_codex and clean != content
            else existing is None
        )
        profile = replace(profile, bashrc=str(path), bashrc_created=created)
        new = Entry("file", clean + block, existing.mode if existing else 0o644)
    elif clean != content:
        new = (
            None if not clean and previous.bashrc_created
            else Entry("file", clean, existing.mode)
        )
    else:
        return profile, []
    return profile, [(path, existing, new)]


def launcher_changes(root, previous, profile):
    desired = {}
    if profile:
        for name in profile.commands:
            desired[Path(profile.bin_dir) / name] = launcher(root, name)
    old = {}
    if previous:
        for name in previous.commands:
            old[Path(previous.bin_dir) / name] = launcher(root, name)
    changes = []
    for path, new in desired.items():
        existing = snapshot(path)
        if existing is not None and not is_equivalent_link(existing, new):
            raise InstallError(f"{path} already exists and is not an installer link")
        resolved = shutil.which(path.name)
        if resolved and Path(os.path.abspath(resolved)) != path:
            warn(f"{path.name} currently resolves to {resolved}; existing file will be kept")
        changes.append((path, existing, new))
    for path, was in old.items():
        if path in desired:
            continue
        existing = snapshot(path)
        if is_equivalent_link(existing, was):
            changes.append((path, existing, None))
        elif existing is not None:
            warn(f"kept the changed command entry {path}")
    return changes


def curl(url, *arguments):
    executable = shutil.which("curl")
    if executable is None:
        raise InstallError("curl is required to look up GitHub releases")
    return subprocess.check_output(
        [executable, "--fail", "--location", "--silent", "--show-error", *arguments, url],
        text=True,
    ).strip()


def is_remote(source):
    return urlsplit(source).scheme in ("https", "http")


def with_path(source, path):
    pieces = urlsplit(source)
    return urlunsplit(pieces._replace(path=path))


def checksum_source(source):
    if is_remote(source):
        return with_path(source, urlsplit(source).path + ".sha256")
    return source + ".sha256"


def companion(source, name):
    if is_remote(source):
        return with_path(source, urlsplit(source).path.rpartition("/")[0] + "/" + name)
    return source.rpartition("/")[0] + "/" + name if "/" in source else name


def fetch(source, destination):
    if is_remote(source):
        if shutil.which("curl"):
            curl(source, "--output", str(destination))
        elif shutil.which("wget"):
            subprocess.run(["wget", "-q", source, "-O", destination], check=True)
        else:
            raise InstallError("curl or wget is required for remote downloads")
    else:
        shutil.copyfile(source.removeprefix("file://"), destination)


def resolve_wheels(args, profile, wizard):
    source = args.wheel
    version = (args.version or "").removeprefix("v")
    latest = not source and not version
    if source:
        name = Path(urlsplit(source).path if is_remote(source) else source).name
        match = re.fullmatch(rf"codexdeck-({VERSION_PATTERN})-py3-none-any\.whl", name)
        if match is None:
            raise InstallError("expected a codexdeck-VERSION-py3-none-any.whl monitor wheel")
        if version and match[1] != version:
            raise InstallError("the monitor wheel does not match --version")
        version = match[1]
    else:
        repo = os.environ.get("CODEXDECK_REPOSITORY", "Telecaster2147/CodexDeck")
        if latest:
            url = curl(
                f"https://github.com/{repo}/releases/latest",
                "--output", "/dev/null", "--write-out", "%{url_effective}",
            )
            version = url.rsplit("/", 1)[-1].removeprefix("v")
        if not re.fullmatch(VERSION_PATTERN, version):
            raise InstallError(f"invalid release version: {version}")
        name = f"codexdeck-{version}-py3-none-any.whl"
        source = f"https://github.com/{repo}/releases/download/v{version}/{name}"
    wheels = [(name, source, args.checksum or checksum_source(source))]
    if profile == "full":
        name = f"codexdeck_management-{version}-py3-none-any.whl"
        management = args.management_wheel or companion(source, name)
        observed_name = Path(urlsplit(management).path if is_remote(management) else management).name
        if observed_name != name:
            raise InstallError(f"management wheel must match monitor version {version}: expected {name}")
        if latest and not args.management_wheel:
            status = curl(management, "--head", "--no-fail", "--output", "/dev/null",
                          "--write-out", "%{http_code}")
            if status == "404":
                raise InstallError(wizard.label(
                    f"Latest release v{version} has no matching management wheel. "
                    "Full installation is paused. Retry once a full release is published.",
                    f"最新发布 v{version} 缺少同版本的管理 wheel。"
                    "已暂停完整版安装，请在完整版发布后重试。",
                ))
            if status != "200":
                raise InstallError(wizard.label(
                    f"Could not check the management wheel for v{version} (HTTP {status}).",
                    f"无法检查 v{version} 的管理 wheel（HTTP {status}）。",
                ))
        wheels.append((name, management, args.management_checksum or checksum_source(management)))
    return version, wheels


def obtain_wheels(wheels, temporary):
    assets = []
    for name, source, checksum in wheels:
        print(f"  {name}", flush=True)
        wheel = temporary / name
        check = wheel.with_suffix(".whl.sha256")
        fetch(source, wheel)
        fetch(checksum, check)
        expected = re.search(rb"(?i)\b[0-9a-f]{64}\b", check.read_bytes())
        if expected is None:
            raise InstallError(f"missing SHA-256 digest for {name}")
        digest = hashlib.sha256()
        with wheel.open("rb") as stream:
            for block in iter(lambda: stream.read(65536), b""):
                digest.update(block)
        if digest.hexdigest().encode() != expected[0].lower():
            raise InstallError(f"SHA-256 verification failed for {name}")
        assets.append(wheel)
    return assets


def runtime_python(profile):
    if profile == "monitor" or sys.version_info >= (3, 11):
        return sys.executable
    for minor in range(11, 16):
        candidate = shutil.which(f"python3.{minor}")
        if candidate:
            return candidate
    raise InstallError("the full profile requires Python 3.11 or newer")


def run_logged(command, output, verbose, *, env=None):
    if not verbose:
        subprocess.run(command, stdout=output, stderr=subprocess.STDOUT, env=env, check=True)
        return
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env) as child:
        try:
            while data := child.stdout.read1(8192):
                output.write(data)
                sys.stdout.buffer.write(data)
                sys.stdout.buffer.flush()
            if status := child.wait():
                raise subprocess.CalledProcessError(status, command)
        except BaseException:
            child.kill()
            raise


def provision(target, python, assets, no_index, wheelhouse, wizard, root):
    cached = target / "wheels"
    install_env = os.environ.copy()
    for name in ("PIP_TARGET", "PIP_PREFIX", "PIP_ROOT", "PIP_USER", "PIP_REQUIRE_VIRTUALENV"):
        install_env.pop(name, None)
    options = ["--no-index"] if no_index else []
    if wheelhouse:
        options.extend(("--find-links", str(wheelhouse)))
    with wizard.open_log(root) as output:
        def run(command, *, env=None):
            output.write(f"\n$ {shlex.join(map(str, command))}\n".encode(errors="backslashreplace"))
            output.flush()
            run_logged(command, output, wizard.verbose, env=env)

        run([python, "-I", "-m", "venv", target])
        cached.mkdir()
        pip = [target / "bin/python", "-I", "-m", "pip", "--disable-pip-version-check",
               "--no-cache-dir"]
        run([*pip, "download", "--progress-bar", "off", "--only-binary=:all:",
             "--dest", cached, *options, *assets], env=install_env)
        run([*pip, "install", "--progress-bar", "off", "--no-index",
             "--find-links", cached, *assets], env=install_env)
        run([*pip, "check"], env=install_env)


def test_commands(bin_dir, profile, *, check_packages=False):
    bin_dir = Path(bin_dir)
    with tempfile.TemporaryDirectory(prefix="codexdeck-smoke-") as smoke:
        env = {
            **os.environ,
            "HOME": smoke,
            "CODEX_HOME": f"{smoke}/codex",
            "CODEX_SQLITE_HOME": f"{smoke}/codex",
            "CODEX_AUTO_DIR": f"{smoke}/auto",
            "XDG_CONFIG_HOME": f"{smoke}/config",
            "XDG_DATA_HOME": f"{smoke}/data",
            "XDG_STATE_HOME": f"{smoke}/state",
            "XDG_CACHE_HOME": f"{smoke}/cache",
            "PYTHONNOUSERSITE": "1",
        }
        env.pop("PYTHONPATH", None)
        env.pop("PYTHONHOME", None)
        if check_packages:
            script = (
                "import sys; from importlib.metadata import version; "
                "sys.exit(0 if all(version(name) == sys.argv[1] for name in sys.argv[2:]) else 1)"
            )
            distributions = ["codexdeck"]
            if profile.profile == "full":
                distributions.append("codexdeck-management")
            subprocess.run(
                [bin_dir / "python", "-I", "-c", script, profile.version, *distributions],
                check=True, env=env,
            )
            if os.path.lexists(bin_dir / "codex"):
                raise InstallError("the isolated runtime must not supply a codex executable")
        for name in profile.commands:
            command = bin_dir / name
            if not command.is_file() or not os.access(command, os.X_OK):
                raise InstallError(f"missing executable: {command}")
            if name == "codex-r":
                continue
            option = "--version" if name == "codexdeck" else "--help"
            subprocess.run(
                [command, option], stdout=subprocess.DEVNULL, check=True, timeout=30, env=env
            )

@contextlib.contextmanager
def new_version(root, version):
    versions = root / "versions"
    versions.mkdir(mode=0o700, exist_ok=True)
    target = versions / f"{version}-{secrets.token_hex(6)}"
    target.mkdir(mode=0o700)
    try:
        yield target
    except BaseException:
        current = root / "current"
        if not current.is_symlink() or os.readlink(current) != str(target):
            shutil.rmtree(target)
        raise


def current_change(root, previous_target, target):
    current = root / "current"
    before = snapshot(current)
    if previous_target:
        unchanged = is_equivalent_link(before, Entry("link", str(previous_target)))
    else:
        unchanged = before is None
    if not unchanged:
        raise InstallError(f"{current} changed during installation")
    return current, before, Entry("link", str(target)) if target else None

def deactivate_change(target):
    path = target / WRAPPER_FLAG
    before = snapshot(path)
    if before is None:
        return []
    if before != Entry("file", b"", 0o600):
        raise InstallError(f"wrapper flag was changed; review {path} before disabling")
    return [(path, before, None)]


def install_plan(root, args, previous, default_bin, profile_name, wrap, wizard):
    if profile_name == "monitor" and wrap == "yes":
        raise InstallError("--wrap-codex yes requires --profile full")
    if profile_name == "monitor" and (args.management_wheel or args.management_checksum):
        raise InstallError("--management-wheel and --management-checksum require --profile full")
    wrap = profile_name == "full" and wrap == "yes"
    with wizard.stage(2, 5, wizard.label("Resolving the package", "解析安装包"), wizard.label(
        "Check the release version, network access or local wheel path.",
        "请检查发布版本、网络连接或本地 wheel 路径。",
    )):
        python = runtime_python(profile_name)
        version, wheels = resolve_wheels(args, profile_name, wizard)
    if profile_name == "full" and not shutil.which("codex"):
        warn(wizard.label("Install native Codex to launch or resume sessions.",
                          "启动或恢复会话需要安装原生 Codex。"))
    bin_dir = default_bin
    if previous and not (args.bin_dir or os.environ.get("CODEXDECK_BIN_DIR")):
        bin_dir = Path(previous.bin_dir)
    if any(path == bin_dir or path in bin_dir.parents for path in native_data_paths()):
        raise InstallError(f"select a dedicated command directory: {bin_dir}")
    profile = Profile(version, profile_name, wrap, str(bin_dir))
    profile, shell_changes = wrapper_change(root, previous, profile, removing=not wrap)
    links = launcher_changes(root, previous, profile)
    wrapper = wizard.label("on", "启用") if wrap else wizard.label("off", "关闭")
    previous_version = f"{previous.version} → " if previous else ""
    choice = wizard.label(*PROFILE_CHOICES[int(profile_name == "full")])
    print(f"\n  CodexDeck {previous_version}{version} · {choice} · Bash {wrapper}")
    wizard.field("Data", "安装目录", root)
    wizard.field("Commands", "命令目录", bin_dir)
    if not wizard.interactive or not any(before != after for _, before, after in links):
        print(f"    {', '.join(profile.commands)}")
    for path, before, after in links:
        if before != after:
            print(f"    {'+' if after else '-'} {terminal_text(path)}")
    if shell_changes:
        wizard.field("Update shell file", "修改启动文件", shell_changes[0][0])
    print(wizard.label("  Codex homes, sessions and rotation data are retained",
                       "  保留 Codex Home、会话和轮换数据"), flush=True)
    if profile_name == "full":
        print(wizard.label(
            "  Session sync is on by default. Managed resume lists can show sessions from other accounts in a shared library.",
            "  会话同步默认开启。受管恢复列表可显示同一共享库内其他账号的会话。",
        ))
        print(wizard.label(
            "  To turn off sync, run codex-a session-sync off. Shared files remain shared.",
            "  运行 codex-a session-sync off 可关闭同步。已共享的文件仍然共享。",
        ), flush=True)
    return profile, links, shell_changes, wheels, python


def install(root, args, previous_target, plan, source, wizard):
    profile, links, shell_changes, wheels, python = plan
    version, wrap, bin_dir = profile.version, profile.wrap_codex, Path(profile.bin_dir)
    with contextlib.ExitStack() as stack:
        with wizard.stage(3, 5, wizard.label(
            "Fetching and verifying release wheels", "获取并校验安装包"
        ), wizard.label(
            "Check the wheel and SHA-256 sources. Retry with matching release files.",
            "请检查 wheel 和 SHA-256 文件来源，再用同版本文件重试。",
        )):
            temporary = stack.enter_context(tempfile.TemporaryDirectory(prefix="codexdeck-install-"))
            assets = obtain_wheels(wheels, Path(temporary))
        with wizard.stage(4, 5, wizard.label(
            "Provisioning the isolated runtime", "构建隔离运行环境"
        ), wizard.label(
            "Check the log for Python venv support or missing dependency wheels.",
            "请查阅日志，检查 Python venv 支持和依赖 wheel 是否齐全。",
        )):
            target = stack.enter_context(new_version(root, version))
            provision(target, python, assets, args.no_index, args.wheelhouse, wizard, root)
        with wizard.stage(5, 5, wizard.label(
            "Verifying commands and activating", "验证命令并启用"
        ), wizard.label(
            "Review the reported command paths and Bash startup file before retrying.",
            "请检查提示中的命令路径和 Bash 启动文件，再重试。",
        )):
            test_commands(target / "bin", profile, check_packages=True)
            (target / PROFILE_FILE).write_bytes(profile.encode())
            if wrap:
                (target / WRAPPER_FLAG).touch(mode=0o600)
            tool = root / TOOL_FILE
            before_tool = snapshot(tool)
            if before_tool is not None and (
                before_tool.kind != "file" or not before_tool.data.startswith(b"# CodexDeck installer\n")
            ):
                raise InstallError(f"{tool} is not an owned installer script")
            tool_change = (tool, before_tool, Entry("file", source, 0o600))
            bin_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            changes = [*links, *shell_changes, tool_change, current_change(root, previous_target, target)]
            with apply_changes(changes):
                test_commands(bin_dir, profile)
    retire(previous_target)


def finish_install(root, plan, wizard):
    profile, _, shell_changes, _, _ = plan
    command = Path(profile.bin_dir) / "codexdeck"
    print(f"\n  {wizard.blue(wizard.label('INSTALLATION COMPLETE', '安装完成'))}")
    print(f"  {wizard.label('Version', '版本')}  {profile.version}")
    wizard.field("Data", "安装目录", root)
    wizard.field("Run now", "启动命令", shlex.quote(str(command)))
    wizard.show_log(sys.stdout)
    if profile.wrap_codex or shell_changes:
        print(wizard.label("  Open a new Bash terminal for the updated codex command.",
                           "  请开启新的 Bash 终端以使用更新后的 codex 命令。"))
    if wizard.interactive:
        try:
            if profile.profile == "full":
                print(wizard.label(
                    "  F1 Monitor   F2 Homes   F3 Library   F4 Maintenance",
                    "  F1 运行   F2 Home 切换   F3 会话库   F4 维护",
                ))
                wizard.field("Switch Home", "切换 Home", "codexdeck auto use")
            print(wizard.label("  Press ? in the dashboard for shortcuts.",
                               "  进入看板后按 ? 查看快捷键。"))
            launch = wizard.menu("Launch CodexDeck?", "立即启动 CodexDeck？", (
                ("Launch", "启动"), ("Finish", "完成"),
            ), default=1)
        except (WizardCancelled, KeyboardInterrupt):
            return
        if launch == 0:
            sys.stdout.flush()
            os.execv(command, [str(command)])


def path_in_tree(candidate, prefixes):
    if not candidate:
        return False
    cleaned = candidate[:-10] if candidate.endswith(" (deleted)") else candidate
    if any(cleaned == prefix or cleaned.startswith(prefix + "/") for prefix in prefixes):
        return True
    if os.path.isabs(cleaned):
        normalized = os.path.normpath(cleaned)
        if any(normalized == prefix or normalized.startswith(prefix + "/") for prefix in prefixes):
            return True
    return False


def active_pids_using(target, proc_root=Path("/proc")):
    raw = Path(os.path.abspath(target))
    resolved = Path(target).resolve()
    prefixes = {prefix for prefix in (str(raw).rstrip("/"), str(resolved).rstrip("/")) if prefix}
    if not prefixes:
        return []
    self_pid = os.getpid()
    pids = []
    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return pids
    for entry in entries:
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid == self_pid:
            continue
        matched = False
        try:
            exe = os.readlink(entry / "exe")
        except OSError:
            exe = ""
        if path_in_tree(exe, prefixes):
            matched = True
        if not matched:
            try:
                raw_cmdline = (entry / "cmdline").read_bytes()
            except OSError:
                raw_cmdline = b""
            if raw_cmdline:
                cwd = None
                for item in raw_cmdline.split(b"\0"):
                    if not item:
                        continue
                    arg = os.fsdecode(item)
                    if path_in_tree(arg, prefixes):
                        matched = True
                        break
                    if not os.path.isabs(arg) and "/" in arg:
                        if cwd is None:
                            try:
                                cwd = os.readlink(entry / "cwd")
                            except OSError:
                                cwd = ""
                        if cwd and path_in_tree(os.path.join(cwd, arg), prefixes):
                            matched = True
                            break
        if matched:
            pids.append(pid)
    pids.sort()
    return pids


def retire(target):
    if not target:
        return
    pids = active_pids_using(target)
    if pids:
        pid_list = ", ".join(str(pid) for pid in pids)
        warn(f"kept the in-use version {target} (active PIDs: {pid_list})")
        return
    try:
        shutil.rmtree(target)
    except OSError as error:
        warn(f"could not remove the inactive version {target}: {error}")


def purge_preferences(directory):
    if directory and directory.is_dir():
        (directory / "preferences.json").unlink(missing_ok=True)
        if not any(directory.iterdir()):
            directory.rmdir()


def review_uninstall(wizard, root, previous, changes, preferences, action, target=None):
    if not wizard.interactive:
        return
    wizard.start()
    print(f"\n  {wizard.blue(wizard.label(*action))}")
    if previous:
        print(f"  CodexDeck {previous.version} · {previous.profile}")
    wizard.field("Data", "安装目录", root)
    for path, before, after in changes:
        if before != after:
            print(f"  {'-' if after is None else '~'} {terminal_text(path)}")
    if target:
        print(f"  - {terminal_text(target)}")
    if preferences:
        print(f"  - {terminal_text(preferences / 'preferences.json')}")
    print(wizard.label("  Codex homes, sessions and rotation data are retained",
                       "  保留 Codex Home、会话和轮换数据"), flush=True)
    if wizard.menu("Review changes", "确认卸载", (
        ("Apply changes", "执行变更"), ("Cancel", "取消"),
    ), default=1) != 0:
        wizard.cancel()


def uninstall(root, args, target, previous, default_bin, wizard):
    preferences = preferences_path(root) if args.purge_config else None
    path_hint = wizard.label("Check the reported paths and permissions, then retry.",
                             "请检查提示中的路径与权限，再重试。")
    if previous is None:
        unmanaged = snapshot(default_bin / "codexdeck")
        if unmanaged is not None:
            warn(f"kept the untracked command entry {default_bin / 'codexdeck'}")
        if preferences:
            review_uninstall(wizard, root, None, (), preferences,
                             ("Remove preferences", "清除偏好设置"))
            with wizard.stage(1, 1, wizard.label("Removing preferences", "清除偏好设置"), path_hint):
                purge_preferences(preferences)
        print(wizard.label("No active CodexDeck installation found.", "未找到运行中的 CodexDeck 安装。"))
        return
    if (args.bin_dir or os.environ.get("CODEXDECK_BIN_DIR")) and Path(previous.bin_dir) != default_bin:
        raise InstallError(f"the installation uses a different command directory: {previous.bin_dir}")
    if args.disable_wrapper and not previous.wrap_codex:
        print(wizard.label("The Bash wrapper is off.", "Bash 接管已关闭。"))
        return
    if args.remove_management and previous.profile == "monitor":
        print(wizard.label("The monitor profile is already installed.", "已安装基础监控版。"))
        return
    profile = replace(previous, wrap_codex=False, bashrc=None, bashrc_created=False)
    _, shell_changes = wrapper_change(root, previous, profile, removing=True)
    if args.disable_wrapper:
        path = target / PROFILE_FILE
        changes = [*shell_changes, *deactivate_change(target),
                   (path, snapshot(path), Entry("file", profile.encode(), 0o644))]
        review_uninstall(wizard, root, previous, changes, None,
                         ("Disable Bash takeover", "关闭 Bash 接管"))
        with wizard.stage(1, 1, wizard.label("Disabling Bash takeover", "关闭 Bash 接管"), path_hint):
            with apply_changes(changes):
                pass
        print(wizard.label("Bash wrapper disabled. Open a new Bash terminal for the native command.",
                           "Bash 接管已关闭。请开启新的 Bash 终端使用原生命令。"))
        return
    if args.remove_management:
        profile = replace(profile, profile="monitor")
        links = launcher_changes(root, previous, profile)
        review_uninstall(wizard, root, previous, [*links, *shell_changes], None,
                         ("Keep monitor, remove management", "保留监控版，卸载管理功能"), target)
        switch_to_monitor(root, target, profile, [*links, *shell_changes], wizard)
        return
    links = launcher_changes(root, previous, None)
    changes = [*links, *shell_changes, current_change(root, target, None)]
    tool = root / TOOL_FILE
    installed_tool = snapshot(tool)
    if installed_tool is not None:
        if installed_tool.kind == "file" and installed_tool.data.startswith(b"# CodexDeck installer\n"):
            changes.append((tool, installed_tool, None))
        else:
            warn(f"kept the changed installer helper {tool}")
    review_uninstall(wizard, root, previous, changes, preferences,
                     ("Remove CodexDeck", "卸载 CodexDeck"), target)
    with wizard.stage(1, 2, wizard.label("Removing command and shell entries", "移除命令和接管配置"),
                      path_hint):
        with apply_changes(changes):
            pass
    with wizard.stage(2, 2, wizard.label("Cleaning up the inactive runtime", "清理停用的运行环境"),
                      path_hint):
        retire(target)
        purge_preferences(preferences)
    print(f"\n  {wizard.blue(wizard.label('CodexDeck was removed.', 'CodexDeck 已卸载。'))}")
    if shell_changes:
        print(wizard.label("  Open a new Bash terminal for the native command.",
                           "  请开启新的 Bash 终端以使用原生命令。"))


def switch_to_monitor(root, target, profile, changes, wizard):
    cache = target / "wheels"
    assets = [cache / f"codexdeck-{profile.version}-py3-none-any.whl"]
    with new_version(root, profile.version) as monitor:
        with wizard.stage(1, 2, wizard.label("Preparing the monitor runtime", "准备监控版运行环境"),
                          wizard.label("Check the log and the installed wheel cache.",
                                       "请检查日志及安装包缓存。")):
            provision(monitor, target / "bin/python", assets, True, cache, wizard, root)
            test_commands(monitor / "bin", profile, check_packages=True)
            (monitor / PROFILE_FILE).write_bytes(profile.encode())
        with wizard.stage(2, 2, wizard.label("Activating monitor only", "启用基础监控版")):
            with apply_changes([*changes, current_change(root, target, monitor)]):
                test_commands(profile.bin_dir, profile)
            retire(target)
    print(wizard.label("Management was removed. The monitor profile remains installed.",
                       "管理组件已移除，基础监控版可继续使用。"))
    wizard.show_log(sys.stdout)


def preferences_path(root):
    directory = CONFIG_HOME / "codexdeck"
    if directory.is_symlink():
        raise InstallError(f"{directory} is a symlink")
    directory = directory.resolve()
    if overlaps(directory, {root, *native_data_paths()}):
        raise InstallError(f"cannot purge an overlapping preferences directory: {directory}")
    return directory


def interrupt(signum, frame):
    raise InterruptedError("operation interrupted")


def check_system(wizard):
    with wizard.stage(1, 5, wizard.label("System check", "环境检测")):
        if not shutil.which("ps"):
            raise InstallError("ps is required; install the procps package and try again")
        system = os.uname()
        wsl = (os.environ.get("WSL_DISTRO_NAME") or os.environ.get("WSL_INTEROP")
               or "microsoft" in system.release.lower())
        ssh = any(os.environ.get(key) for key in ("SSH_CONNECTION", "SSH_TTY", "SSH_CLIENT"))
        terminal = shutil.get_terminal_size((80, 24))
        host = "WSL" if wsl else "Linux"
        connection = "SSH" if ssh else wizard.label("local terminal", "本地终端")
        print(f"  {host} · {system.machine} · {connection} · {terminal.columns}×{terminal.lines}")
        wizard.field("Python", "Python", f"{sys.version.split()[0]}  {sys.executable}")
        native = shutil.which("codex")
        wizard.field("codex", "codex", native or wizard.label("not found on PATH", "PATH 中未找到"))
        if not shutil.which("ss"):
            warn(wizard.label("ss is unavailable; network evidence is limited",
                              "未找到 ss，网络诊断信息受限。"))


def main(mode, argv, source=b""):
    args = parse_args(mode, argv)
    wizard = Wizard(mode, args)
    try:
        for signum in (signal.SIGHUP, signal.SIGTERM):
            signal.signal(signum, interrupt)
        if sys.platform != "linux":
            raise InstallError("Linux is required")
        root = safe_root(args.install_root or os.environ.get("CODEXDECK_INSTALL_ROOT") or DEFAULT_ROOT)
        default_bin = Path(args.bin_dir or os.environ.get("CODEXDECK_BIN_DIR") or DEFAULT_BIN).resolve()
        if mode == "uninstall" and not root.exists():
            uninstall(root, args, None, None, default_bin, wizard)
            return
        if mode == "install":
            wizard.start()
            check_system(wizard)
            if wizard.interactive:
                preview = read_profile(root, default_bin)
                plan = configure_install(root, args, preview[1], default_bin, wizard)
        with install_lock(root):
            target, previous = read_profile(root, default_bin)
            if mode == "install":
                if wizard.interactive:
                    if (target, previous) != preview:
                        raise InstallError("the installation changed during review; run setup again")
                else:
                    plan = configure_install(root, args, previous, default_bin, wizard)
                install(root, args, target, plan, source, wizard)
            else:
                uninstall(root, args, target, previous, default_bin, wizard)
        if mode == "install":
            finish_install(root, plan, wizard)
    except (InstallError, OSError, subprocess.SubprocessError, KeyboardInterrupt) as error:
        if isinstance(error, subprocess.CalledProcessError):
            detail = f"subprocess failed with exit status {error.returncode}"
        elif isinstance(error, subprocess.TimeoutExpired):
            detail = f"subprocess timed out after {error.timeout}s"
        else:
            detail = str(error) or "operation interrupted"
        print(f"codexdeck {mode}: {terminal_text(detail)}", file=sys.stderr)
        wizard.show_log(sys.stderr)
        if wizard.failure_hint:
            print(f"  {wizard.failure_hint}", file=sys.stderr)
        raise SystemExit(1) from None
PYTHON
)

for python in python3 python; do
    if command -v "$python" >/dev/null 2>&1 &&
        "$python" -I -c 'import sys; sys.exit(sys.version_info < (3, 10))'; then
        launcher='
import sys
runtime = sys.argv.pop(1)
exec(compile(runtime, "install.sh", "exec"))
source = b"# CodexDeck installer\n# Wizard CLI 1\n" + runtime.encode() + b"\nmain(\"uninstall\", sys.argv[1:])\n"
main("install", sys.argv[1:], source)
'
        exec "$python" -I -c "$launcher" "$runtime" "$@"
    fi
done
printf '%s\n' 'codexdeck install: Python 3.10 or newer is required' >&2
exit 1
