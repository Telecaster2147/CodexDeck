"""Match process trees to commands and reconcile OS jobs."""

from __future__ import annotations

import re
import shlex
from pathlib import Path
from typing import Any

from codexdeck.codex.terminal_buffer import _TerminalSession
from codexdeck.models import RolloutIdentity, SessionIdentity

TERMINAL_OS_FALLBACK_MIN_AGE_SECONDS = 10.0


class TerminalProcessMixin:
    """Match process trees to commands and reconcile OS jobs."""

    sessions: dict[str | SessionIdentity, dict[str, _TerminalSession]]
    process_ids: dict[str | SessionIdentity, dict[tuple[str | RolloutIdentity, str], str]]
    _correlation_key: Any
    apply: Any

    @staticmethod
    def _command_matches_child(
        command: str,
        child_command: str,
        *,
        exact_only: bool = False,
    ) -> bool:
        if not command or not child_command:
            return False

        normalized_command = " ".join(command.split())
        normalized_child = " ".join(child_command.split())
        if normalized_command in normalized_child:
            return True
        if exact_only:
            return False

        def tokens(value: str) -> list[str]:
            try:
                values = shlex.split(value)
            except ValueError:
                values = value.split()
            return [Path(token).name.lower() for token in values if token]

        def executable(value: str) -> str:
            return re.sub(r"[\d.]+$", "", Path(value).name.lower())

        def shell_script_tokens(value: str) -> list[str]:
            try:
                values = shlex.split(value)
            except ValueError:
                values = value.split()
            for index, token in enumerate(values[:-1]):
                if Path(token).name.lower() not in {"sh", "bash", "dash", "zsh"}:
                    continue
                if values[index + 1] != "-c" or index + 2 >= len(values):
                    continue
                script = " ".join(values[index + 2 :]).casefold()
                return re.findall(r"[a-z0-9_./:=+-]+", script)
            return []

        command_script = shell_script_tokens(command)
        child_script = shell_script_tokens(child_command)
        if len(command_script) >= 2 and child_script:
            child_token_set = set(child_script)
            if all(token in child_token_set for token in command_script):
                return True

        command_tokens = tokens(command)
        child_tokens = tokens(child_command)
        if not command_tokens or not child_tokens:
            return False
        if executable(command_tokens[0]) != executable(child_tokens[0]):
            return False
        if len(child_tokens) == 1:
            return True
        required = [
            token for token in command_tokens[1:] if not token.startswith("-") and "=" not in token
        ]
        return bool(required) and all(token in child_tokens for token in required)

    @staticmethod
    def _os_process_id(child: object) -> str:
        identity = getattr(child, "identity", None)
        pid = getattr(identity, "pid", None)
        start_time = getattr(identity, "start_time", None)
        if not isinstance(pid, int) or not isinstance(start_time, int):
            return ""
        return f"os:{pid}:{start_time}"

    @staticmethod
    def _os_pid(process_id: str) -> int | None:
        if not process_id.startswith("os:"):
            return None
        try:
            return int(process_id.split(":", 2)[1])
        except (IndexError, ValueError):
            return None
