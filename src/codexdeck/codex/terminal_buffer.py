"""Bounded terminal chunks and transcript summaries."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

from codexdeck.codex.terminal_protocol import TerminalUpdate
from codexdeck.models import (
    TerminalCapability,
    TerminalChunk,
    TerminalIdentity,
    TerminalSessionSummary,
)

MAX_TERMINAL_BYTES = 2 * 1024 * 1024


MAX_TERMINAL_CHUNKS = 4_000


@dataclass
class _TerminalSession:
    terminal_id: str
    root_call_id: str = ""
    process_id: str = ""
    turn_id: str = ""
    command: str = ""
    cwd: str = ""
    status: str = "unknown"
    exit_code: int | None = None
    capability: TerminalCapability = TerminalCapability.METADATA_ONLY
    started_at: float | None = None
    completed_at: float | None = None
    last_output_at: float | None = None
    dropped_bytes: int = 0
    upstream_truncated: bool = False
    stale: bool = False
    source: str = "rollout"
    last_state_at: float = 0.0
    process_active: bool = False
    os_confirmed: bool = False
    os_match_windows: int = 0
    pending_os_process_id: str = ""
    os_miss_windows: int = 0
    last_os_seen_at: float | None = None
    chunks: deque[TerminalChunk] = field(default_factory=deque)
    retained_bytes: int = 0
    identity: TerminalIdentity | None = None
    association_status: str = "unresolved"
    correlation_source: str = ""
    association_reason: str = "missing_correlation_identity"

    def append(self, update: TerminalUpdate, sequence: int) -> None:
        text = update.output
        if update.cumulative and text and self.chunks:
            current = "".join(chunk.text for chunk in self.chunks if chunk.stream != "system")
            if text == current or current.endswith(text):
                text = ""
            elif text.startswith(current):
                text = text[len(current) :]
            elif current and current in text:
                text = text.split(current, 1)[1]
            elif current:
                text = "\n[final aggregate]\n" + text
        if not text:
            return
        encoded = text.encode("utf-8", errors="replace")
        self.chunks.append(
            TerminalChunk(
                source_id=update.source_id,
                observed_at=update.observed_at,
                stream=update.stream,
                text=text,
                sequence=sequence,
            )
        )
        self.retained_bytes += len(encoded)
        self.last_output_at = update.observed_at
        while self.chunks and (
            len(self.chunks) > MAX_TERMINAL_CHUNKS or self.retained_bytes > MAX_TERMINAL_BYTES
        ):
            removed = self.chunks.popleft()
            size = len(removed.text.encode("utf-8", errors="replace"))
            self.retained_bytes = max(0, self.retained_bytes - size)
            self.dropped_bytes += size

    def summary(self) -> TerminalSessionSummary:
        chunks = tuple(self.chunks)
        if self.dropped_bytes:
            marker = TerminalChunk(
                source_id=f"trim:{self.terminal_id}",
                observed_at=self.last_output_at or self.started_at or 0.0,
                stream="system",
                text=f"[CodexDeck dropped {self.dropped_bytes} earlier bytes]\n",
                sequence=-1,
            )
            chunks = (marker, *chunks)
        return TerminalSessionSummary(
            terminal_id=self.terminal_id,
            root_call_id=self.root_call_id,
            process_id=self.process_id,
            turn_id=self.turn_id,
            command=self.command,
            cwd=self.cwd,
            status=self.status,
            exit_code=self.exit_code,
            capability=self.capability,
            started_at=self.started_at,
            completed_at=self.completed_at,
            last_output_at=self.last_output_at,
            retained_bytes=self.retained_bytes,
            dropped_bytes=self.dropped_bytes,
            upstream_truncated=self.upstream_truncated,
            stale=self.stale,
            process_active=self.process_active,
            source=self.source,
            association_status=self.association_status,
            correlation_source=self.correlation_source,
            association_reason=self.association_reason,
            chunks=chunks,
            identity=self.identity,
        )
