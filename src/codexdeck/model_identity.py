"""Process, instance, session and terminal identities."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class ProcessIdentity:
    pid: int
    start_time: int

    @property
    def key(self) -> str:
        return self.storage_key

    @property
    def storage_key(self) -> str:
        return f"{self.pid}:{self.start_time}"

    @property
    def display_key(self) -> str:
        return str(self.pid)


@dataclass(frozen=True)
class InstanceIdentity:
    codex_home: Path
    sqlite_home: Path
    storage_id: str = field(default="", repr=False)

    @classmethod
    def from_storage_key(cls, storage_key: str) -> InstanceIdentity:
        marker = Path("/") / storage_key
        return cls(marker, marker, storage_key)

    @property
    def storage_key(self) -> str:
        if self.storage_id:
            return self.storage_id
        return self.canonical_storage_key

    @property
    def canonical_storage_key(self) -> str:
        payload = f"{self.codex_home}\0{self.sqlite_home}".encode()
        return hashlib.blake2s(payload, digest_size=16).hexdigest()

    @property
    def legacy_storage_key(self) -> str:
        payload = f"{self.codex_home}\0{self.sqlite_home}".encode()
        return hashlib.blake2s(payload, digest_size=8).hexdigest()

    @property
    def canonical_key(self) -> tuple[str, str]:
        return (str(self.codex_home), str(self.sqlite_home))

    @property
    def display_key(self) -> str:
        return self.storage_key[:8]


class InstanceIdentityRegistry:
    """Resolve surrogate IDs without using them as factual identity."""

    def __init__(self) -> None:
        self._canonical_by_storage: dict[str, tuple[str, str]] = {}

    def register(self, identity: InstanceIdentity) -> tuple[str, bool]:
        requested = identity.storage_key
        canonical = identity.canonical_key
        existing = self._canonical_by_storage.get(requested)
        if existing is None or existing == canonical:
            self._canonical_by_storage[requested] = canonical
            return requested, False
        resolved = identity.canonical_storage_key
        suffix = 0
        while (
            resolved in self._canonical_by_storage
            and self._canonical_by_storage[resolved] != canonical
        ):
            suffix += 1
            payload = f"{canonical[0]}\0{canonical[1]}\0{suffix}".encode()
            resolved = hashlib.blake2s(payload, digest_size=16).hexdigest()
        self._canonical_by_storage[resolved] = canonical
        return resolved, True


@dataclass(frozen=True)
class SessionIdentity:
    instance: InstanceIdentity
    session_id: str

    @property
    def storage_key(self) -> str:
        return f"{self.instance.storage_key}:{self.session_id}"

    @property
    def display_key(self) -> str:
        return self.session_id[:8] or self.instance.display_key


@dataclass(frozen=True)
class RolloutIdentity:
    path: Path
    device: int
    inode: int
    generation: int = 0

    @property
    def storage_key(self) -> str:
        return f"{self.device}:{self.inode}:{self.generation}:{self.path}"

    @property
    def display_key(self) -> str:
        return self.path.name


@dataclass(frozen=True)
class TerminalIdentity:
    session: SessionIdentity
    process_id: str
    root_call_id: str
    invocation: int

    @property
    def storage_key(self) -> str:
        anchor = self.process_id or self.root_call_id or "terminal"
        return f"{self.session.storage_key}:{anchor}:{self.invocation}"

    @property
    def display_key(self) -> str:
        return self.process_id or self.root_call_id or f"terminal-{self.invocation}"


@dataclass(frozen=True)
class SocketFlowIdentity:
    local: str
    peer: str
    pid: int
    fd: int | None = None

    @property
    def storage_key(self) -> str:
        fd = "" if self.fd is None else str(self.fd)
        return f"{self.pid}:{fd}:{self.local}->{self.peer}"

    @property
    def display_key(self) -> str:
        return f"{self.local}->{self.peer}"


@dataclass(frozen=True)
class CodexPaths:
    codex_home: Path
    sqlite_home: Path
    state_db: Path
    log_db: Path
    session_index: Path
    sessions_dir: Path
