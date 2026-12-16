"""Lightweight command aliases. Importing this module never starts the dashboard."""

import os
import sys


def auto_menu() -> int:
    from codex_auto.runner import main

    return main(sys.argv[1:] or ["-ac"])


def native() -> int:
    from codex_auto.cli import resolve_real_codex

    try:
        binary = resolve_real_codex()
        os.execv(binary, [binary, *sys.argv[1:]])
    except (OSError, ValueError) as error:
        print(f"codex-r: {error}", file=sys.stderr)
        return 127
