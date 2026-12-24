"""Settings and status for automatic session synchronization."""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

from .cli import edit_settings, load_settings
from .constants import AUTO_DIR
from .homes import active_home

SETTING = "CODEX_AUTO_SESSION_SYNC"


def enabled(directory: Path | None = None) -> bool:
    return load_settings(directory).get(SETTING) != "0"


def set_enabled(directory: Path, value: bool) -> None:
    with edit_settings(directory) as settings:
        settings[SETTING] = "1" if value else "0"


def toggle(directory: Path) -> bool:
    with edit_settings(directory) as settings:
        value = settings.get(SETTING) == "0"
        settings[SETTING] = "1" if value else "0"
    return value


def visibility_notice(*, en: bool = False) -> str:
    if en:
        return "When enabled, the managed resume list can show other accounts’ sessions in the same shared library."
    return "开启后，受管恢复列表可显示同一共享库内其他账号的会话。"


def status_label(directory: Path | None = None, *, en: bool = False) -> str:
    from .session_sync import status

    value = enabled(directory)
    latest = status(directory=directory)
    stamp = "Never" if en else "暂无记录"
    if latest["updated_at"] > 0:
        try:
            stamp = datetime.fromtimestamp(latest["updated_at"]).astimezone().strftime("%m-%d %H:%M")
        except (OSError, OverflowError, ValueError):
            pass
    pending = latest["pending"]
    conflicts = latest["conflicts"]
    if en:
        return f"{'On' if value else 'Off'} · Pending {pending} · Conflicts {conflicts} · Last sync {stamp}"
    return f"{'开' if value else '关'} · 待同步 {pending} · 冲突 {conflicts} · 最近同步 {stamp}"


def cli(args: list[str]) -> int:
    from .session_sync import refresh

    parser = argparse.ArgumentParser(prog="codex-auto session-sync", description="管理共享会话自动同步")
    parser.add_argument("action", choices=("status", "on", "off", "check"), nargs="?", default="status")
    action = parser.parse_args(args).action
    try:
        if action in {"on", "off"}:
            set_enabled(AUTO_DIR, action == "on")
        elif action == "check" and not refresh(active_home(load_settings(AUTO_DIR)), force=True):
            raise RuntimeError("session refresh failed")
        print(f"自动会话同步 · {status_label(AUTO_DIR)}")
        if action in {"on", "status"}:
            print(visibility_notice())
    except (OSError, RuntimeError, ValueError):
        print("[codex-auto] 会话同步操作失败，请检查 Auto 设置和当前 Home。", file=sys.stderr)
        return 2
    return 0
