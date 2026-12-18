"""Match process trees to commands and reconcile OS jobs."""

from __future__ import annotations

import os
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

    @staticmethod
    def _descendant_pids(children: tuple[object, ...], root_pid: int) -> set[int]:
        descendants = {root_pid}
        changed = True
        while changed:
            changed = False
            for child in children:
                identity = getattr(child, "identity", None)
                pid = getattr(identity, "pid", None)
                parent_pid = getattr(child, "parent_pid", None)
                if (
                    isinstance(pid, int)
                    and isinstance(parent_pid, int)
                    and parent_pid in descendants
                    and pid not in descendants
                ):
                    descendants.add(pid)
                    changed = True
        return descendants

    @classmethod
    def _observer_process_ids(cls, children: tuple[object, ...]) -> set[int]:
        child_by_pid = {
            pid: child
            for child in children
            if isinstance(
                pid := getattr(getattr(child, "identity", None), "pid", None),
                int,
            )
        }
        current_pid = os.getpid()
        if current_pid not in child_by_pid:
            return set()
        root_pid = current_pid
        seen: set[int] = set()
        while root_pid not in seen:
            seen.add(root_pid)
            parent_pid = getattr(child_by_pid[root_pid], "parent_pid", None)
            if not isinstance(parent_pid, int) or parent_pid not in child_by_pid:
                break
            root_pid = parent_pid
        return cls._descendant_pids(children, root_pid)

    @staticmethod
    def _top_level_child_pid(child_by_pid: dict[int, object], pid: int) -> int:
        current = pid
        seen: set[int] = set()
        while current not in seen:
            seen.add(current)
            parent = getattr(child_by_pid.get(current), "parent_pid", None)
            if not isinstance(parent, int) or parent not in child_by_pid:
                break
            current = parent
        return current

    @staticmethod
    def _command_executable(command: str) -> str:
        try:
            values = shlex.split(command)
        except ValueError:
            values = command.split()
        return Path(values[0]).name.casefold() if values else ""

    @classmethod
    def _is_internal_job_root(cls, child: object) -> bool:
        executable = cls._command_executable(str(getattr(child, "command", "") or ""))
        return executable in {"codex", "codex-code-mode-host"}

    @classmethod
    def _is_observable_job_root(cls, child: object) -> bool:
        executable = cls._command_executable(str(getattr(child, "command", "") or ""))
        return executable in {
            "bash",
            "bwrap",
            "codex-linux-sandbox",
            "dash",
            "sh",
            "time",
            "timeout",
            "zsh",
        }

    @classmethod
    def _representative_job_command(
        cls,
        children: tuple[object, ...],
        root_pid: int,
    ) -> str:
        child_by_pid = {
            pid: child
            for child in children
            if isinstance(
                pid := getattr(getattr(child, "identity", None), "pid", None),
                int,
            )
        }
        descendants = cls._descendant_pids(children, root_pid)
        wrappers = {
            "bash",
            "bwrap",
            "codex-linux-sandbox",
            "dash",
            "env",
            "sh",
            "time",
            "timeout",
            "zsh",
        }

        def depth(pid: int) -> int:
            value = 0
            current = pid
            seen: set[int] = set()
            while current not in seen:
                seen.add(current)
                parent = getattr(child_by_pid.get(current), "parent_pid", None)
                if not isinstance(parent, int) or parent not in descendants:
                    break
                value += 1
                current = parent
            return value

        ranked: list[tuple[int, int, str]] = []
        for pid in descendants:
            child = child_by_pid.get(pid)
            if child is None:
                continue
            command = str(getattr(child, "command", "") or "")
            if command:
                ranked.append(
                    (
                        int(cls._command_executable(command) not in wrappers),
                        depth(pid),
                        command,
                    )
                )
        return max(ranked, key=lambda item: (item[0], item[1]))[2] if ranked else ""
