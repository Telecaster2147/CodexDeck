"""Resolve session ownership, rollout paths and process ancestry."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from codexdeck.codex.state_store import StateStore, ThreadRecord
from codexdeck.codex.thread_relations import ThreadAncestor, ThreadRelation
from codexdeck.models import (
    AdapterResult,
    InstanceIdentity,
    InstanceSnapshot,
    ProcessInfo,
    SessionHealth,
)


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


class InstanceIdentityMixin:
    """Resolve session ownership, rollout paths and process ancestry."""

    collectors: Any
    instance_templates: dict[InstanceIdentity, InstanceSnapshot]
    live_sessions: dict[Any, SessionHealth]
    log_cursors: dict[Any, int]
    log_process_keys: dict[Any, set[str]]
    process_activity: Any
    _bounded: Any
    _fallback_rollout: Any
    _latest_task: Any
    _open_rollout_paths: Any
    _rollout_header: Any
    _session_names: Any
    _store_for: Any

    def _expand_session_owners(
        self, processes: list[ProcessInfo], sessions_dir: Path, store: StateStore,
        adapter_results: list[AdapterResult],
    ) -> list[ProcessInfo]:
        """Expand open threads while preserving the foreground CLI's ordinary session."""

        expanded: list[ProcessInfo] = []
        for process in processes:
            if process.role not in {"session", "app-server"}:
                expanded.append(process)
                continue
            owners = []
            for path in self._open_rollout_paths(process, sessions_dir):
                session_id, relation = self._rollout_header(path)
                if session_id:
                    owners.append(replace(
                        process, session_id=session_id, rollout_path=str(path),
                        thread_relation=relation,
                    ))
            if process.role == "session":
                if len(owners) > 1:
                    result = store.threads_result(owner.session_id for owner in owners)
                    adapter_results.append(result)
                    records: dict[str, ThreadRecord] = result.value or {}
                    owners = [
                        replace(owner, thread_relation=_merge_thread_relations(
                            owner.thread_relation, records[owner.session_id].relation,
                        )) if owner.session_id in records else owner
                        for owner in owners
                    ]
                related = [owner for owner in owners if owner.thread_relation.kind]
                if not related:
                    expanded.append(process)
                    continue
                path, _ = self._fallback_rollout(
                    process, sessions_dir,
                    excluded_ids={owner.session_id for owner in related},
                )
                main = [
                    owner for owner in owners
                    if not owner.thread_relation.kind and owner.rollout_path == str(path)
                ]
                owners = [*main, *related]
            shared = process.role == "app-server" or len({owner.session_id for owner in owners}) > 1
            expanded.extend(
                [replace(owner, shared_thread_owner=shared) for owner in owners] or [process]
            )
        # Reconnected frontends have no local rollout descriptor. When
        # their private server has one main thread, keep the TTY on that row.
        for index, front in enumerate(expanded):
            if "managed_remote_frontend" not in front.discovery_evidence:
                continue
            roots = [
                owner for owner in expanded
                if owner.role == "app-server" and owner.ppid == front.ppid
                and owner.session_id and not owner.thread_relation.kind
            ]
            if len(roots) == 1:
                expanded[index] = replace(
                    front, session_id=roots[0].session_id, rollout_path=roots[0].rollout_path,
                    thread_relation=roots[0].thread_relation, shared_thread_owner=True,
                )
        return expanded
