"""Resolve session ownership, rollout paths and process ancestry."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from codexdeck.codex.state_store import StateStore, ThreadRecord
from codexdeck.codex.thread_relations import ThreadAncestor, ThreadRelation
from codexdeck.models import AdapterResult, ProcessInfo


@dataclass
class InstanceIdentityStage:
    store: StateStore
    adapter_results: list[AdapterResult]
    sessions_by_pid: dict[int, str]
    rollout_by_pid: dict[int, Path | None]
    records: dict[str, ThreadRecord]
    names: dict[str, str]


@dataclass
class InstanceProcessStage:
    store: StateStore
    adapter_results: list[AdapterResult]
    processes: list[ProcessInfo]
    rollout_paths: set[str]
    thread_ancestors: dict[str, ThreadAncestor]


def _merge_thread_relations(rollout: ThreadRelation, stored: ThreadRelation) -> ThreadRelation:
    if "guardian_review" in {rollout.kind, stored.kind}:
        return rollout if rollout.kind == "guardian_review" else stored
    if "sidechat" in {rollout.kind, stored.kind}:
        return rollout if rollout.kind == "sidechat" else stored
    disagreement = bool(
        rollout.parent_id and stored.parent_id and rollout.parent_id != stored.parent_id
    )
    return ThreadRelation(
        rollout.root_id or stored.root_id,
        rollout.parent_id or stored.parent_id,
        rollout.kind or stored.kind,
        rollout.conflicting or stored.conflicting or disagreement,
        rollout.nickname or stored.nickname,
    )
