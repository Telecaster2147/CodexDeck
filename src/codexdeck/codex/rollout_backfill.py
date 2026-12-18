"""Chunked terminal metadata recovery for truncated rollouts."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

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

    def _advance_terminal_metadata_backfill(
        self,
        path: Path,
        end_offset: int,
        current_updates: tuple[TerminalUpdate, ...],
        *,
        inode: int,
        generation: int,
        allow: bool,
        max_bytes: int,
    ) -> tuple[TerminalUpdate, ...]:
        key = str(path)
        if key not in self.bootstrap_truncated:
            return ()
        state = self.terminal_metadata_backfills.get(key)
        missing_process_ids = (
            self._missing_terminal_process_ids(current_updates) if current_updates else set()
        )
        attempted = self.terminal_metadata_attempted.setdefault(key, set())
        new_process_ids = missing_process_ids - attempted
        if state is not None:
            new_process_ids -= state.process_ids
        if key in self.terminal_metadata_saturated:
            self.terminal_metadata_dropped[key] += len(new_process_ids)
            new_process_ids = set()
        if new_process_ids:
            retained_process_ids = state.process_ids if state is not None else set()
            remaining = max(0, MAX_TERMINAL_METADATA_PROCESS_IDS - len(retained_process_ids))
            selected_process_ids = set(sorted(new_process_ids)[:remaining])
            dropped = len(new_process_ids) - len(selected_process_ids)
            if dropped:
                self.terminal_metadata_saturated.add(key)
                self.terminal_metadata_dropped[key] += dropped
            new_process_ids = selected_process_ids
        if new_process_ids:
            process_ids = new_process_ids | (state.process_ids if state is not None else set())
            process_call_ids: dict[str, set[str]] = {
                process_id: set() for process_id in process_ids
            }
            call_ids: set[str] = set()
            for update in current_updates:
                if update.process_id in process_ids and update.call_id:
                    if len(call_ids) < MAX_TERMINAL_METADATA_CALL_IDS:
                        process_call_ids[update.process_id].add(update.call_id)
                        call_ids.add(update.call_id)
                    else:
                        self.terminal_metadata_saturated.add(key)
                        self.terminal_metadata_dropped[key] += 1
            state = TerminalMetadataBackfillCursor(
                inode=inode,
                next_end=end_offset,
                floor=max(0, end_offset - MAX_TERMINAL_METADATA_BACKFILL),
                process_ids=process_ids,
                generation=generation,
                call_ids=call_ids,
                process_call_ids=process_call_ids,
            )
            self.terminal_metadata_backfills[key] = state
        if state is None or not allow or max_bytes <= 0:
            return ()
        updates, finished = self._terminal_metadata_backfill_step(path, state, max_bytes)
        if finished:
            remaining = max(0, MAX_TERMINAL_METADATA_ATTEMPTED_IDS - len(attempted))
            completed = set(sorted(state.process_ids)[:remaining])
            attempted.update(completed)
            dropped = len(state.process_ids) - len(completed)
            if dropped:
                self.terminal_metadata_saturated.add(key)
                self.terminal_metadata_dropped[key] += dropped
            self.terminal_metadata_backfills.pop(key, None)
        return updates
