"""Chunked terminal metadata recovery for truncated rollouts."""

from __future__ import annotations

from collections import Counter

from codexdeck.codex.rollout_types import TerminalMetadataBackfillCursor
from codexdeck.codex.terminal import TerminalStore, TerminalUpdate

MAX_TERMINAL_METADATA_BACKFILL = 16 * 1024 * 1024


MAX_TERMINAL_METADATA_BACKFILL_CHUNK = 512 * 1024


TERMINAL_METADATA_LINE_OVERLAP = 64 * 1024


MAX_TERMINAL_METADATA_PROCESS_IDS = 64


MAX_TERMINAL_METADATA_ATTEMPTED_IDS = 256


MAX_TERMINAL_METADATA_CALL_IDS = 256


MAX_TERMINAL_METADATA_PENDING_CALLS = 256


MAX_TERMINAL_METADATA_PENDING_UPDATES_PER_CALL = 8


_TERMINAL_METADATA_MARKERS = (
    b"exec_command",
    b"write_stdin",
    b"tools.wait",
    b"Script running with cell ID",
    b"Process running with session ID",
    b"Process exited with code",
    b"Script completed",
    b'"process_id"',
    b'"session_id"',
    b'"cell_id"',
)


class TerminalBackfillMixin:
    """Chunked terminal metadata recovery for truncated rollouts."""

    bootstrap_truncated: set[str]
    terminal_metadata_attempted: dict[str, set[str]]
    terminal_metadata_backfills: dict[str, TerminalMetadataBackfillCursor]
    terminal_metadata_saturated: set[str]
    terminal_metadata_dropped: Counter[str]

    @staticmethod
    def _missing_terminal_process_ids(
        current_updates: tuple[TerminalUpdate, ...],
    ) -> set[str]:
        store = TerminalStore()
        store.apply("bootstrap", current_updates)
        return {
            terminal.process_id
            for terminal in store.summaries("bootstrap")
            if terminal.process_id
            and not terminal.command
            and terminal.status in {"running", "pending", "in_progress", "unknown"}
        }
