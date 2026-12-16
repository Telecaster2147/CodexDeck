"""Select an optional, version-matched dashboard only for the interactive UI."""

from __future__ import annotations

import sys
from collections.abc import Callable
from importlib import import_module
from importlib.util import find_spec

from codexdeck.config import VERSION
from codexdeck.engine import MonitorEngine
from codexdeck.models import MonitorSnapshot
from codexdeck.presentation.tui.textual_app import run_textual_tui

Launch = Callable[[MonitorEngine, bool, bool, bool], MonitorSnapshot]


def _interactive_launcher() -> Launch:
    if find_spec("codexdeck_management") is None:
        return run_textual_tui
    try:
        component = import_module("codexdeck_management")
        if getattr(component, "__version__", None) != VERSION:
            raise ImportError("component version mismatch")
        return import_module("codexdeck_management.dashboard").run_dashboard
    except (ImportError, OSError, SyntaxError, AttributeError):
        print(
            f"管理组件不可用，已切换为只读监控。请安装 Python 3.11+ 和配套管理包 {VERSION}。",
            file=sys.stderr,
        )
        return run_textual_tui


def run_tui(
    engine: MonitorEngine,
    use_color: bool,
    flat: bool,
    show_all: bool = False,
) -> MonitorSnapshot:
    return _interactive_launcher()(engine, use_color, flat, show_all)
