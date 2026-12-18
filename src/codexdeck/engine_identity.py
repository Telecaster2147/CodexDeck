"""Resolve session ownership, rollout paths and process ancestry."""

from __future__ import annotations

import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from codexdeck.codex.paths import ResolvedInstance
from codexdeck.codex.state_store import StateStore, ThreadRecord
from codexdeck.codex.thread_relations import ThreadAncestor, ThreadRelation
from codexdeck.models import (
    AdapterResult,
    AdapterStatus,
    Diagnostic,
    InstanceIdentity,
    InstanceSnapshot,
    ProcessInfo,
    ProcessTreeActivity,
    SessionHealth,
    SessionIdentity,
)
from codexdeck.utils import one_line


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

    def _resolve_instance_identity(
        self,
        *,
        instance_identity: InstanceIdentity,
        instance_id: str,
        processes: list[ProcessInfo],
        resolved: ResolvedInstance,
        instance_diagnostics: list[Diagnostic | str],
    ) -> InstanceIdentityStage:
        state_started = time.monotonic()
        store = self._store_for(instance_identity, resolved.paths)
        adapter_results: list[AdapterResult] = list(store.initialization_results)
        process_keys = {process.stable_key for process in processes}
        if self.log_process_keys.get(instance_identity) != process_keys:
            self.log_cursors[instance_identity] = 0
            self.log_process_keys[instance_identity] = process_keys
        if not store.capabilities.threads:
            instance_diagnostics.append("state DB 不可用或缺少 threads 表")
        if not store.capabilities.logs:
            instance_diagnostics.append("logs DB 不可用，重试诊断可能不完整")

        sessions_by_pid: dict[int, str] = {}
        rollout_by_pid: dict[int, Path | None] = {}
        for process in processes:
            if process.role != "session" or process.rollout_path:
                continue
            rollout_path, session_id = self._fallback_rollout(process, resolved.paths.sessions_dir)
            rollout_by_pid[process.pid] = rollout_path
            if session_id:
                sessions_by_pid[process.pid] = session_id
        unresolved = [
            process.pid
            for process in processes
            if process.role == "session" and not process.session_id
            and process.pid not in sessions_by_pid
        ]
        active_threads_result = store.active_threads_result(
            unresolved,
            cutoff=int(time.time()) - 21600,
        )
        adapter_results.append(active_threads_result)
        if active_threads_result.status in {
            AdapterStatus.PRESENT,
            AdapterStatus.INCOMPLETE,
        }:
            sessions_by_pid.update(dict(active_threads_result.value or {}))
        threads_result = store.threads_result(
            {*sessions_by_pid.values(), *(process.session_id for process in processes)}
        )
        adapter_results.append(threads_result)
        records = (
            dict(threads_result.value or {})
            if threads_result.status
            in {
                AdapterStatus.PRESENT,
                AdapterStatus.ABSENT,
                AdapterStatus.INCOMPLETE,
            }
            else {}
        )
        self.collectors.record(
            f"state_db:{instance_id}",
            state_started,
            (
                threads_result.error_code
                if threads_result.status in {AdapterStatus.FAILED, AdapterStatus.INCOMPLETE}
                else None
                if store.capabilities.threads
                else "sqlite_unsupported"
            ),
        )
        names = self._session_names(instance_identity, resolved.paths.session_index)
        return InstanceIdentityStage(
            store=store,
            adapter_results=adapter_results,
            sessions_by_pid=sessions_by_pid,
            rollout_by_pid=rollout_by_pid,
            records=records,
            names=names,
        )

    def _enrich_instance_processes(
        self,
        *,
        instance_identity: InstanceIdentity,
        processes: list[ProcessInfo],
        resolved: ResolvedInstance,
        identity_stage: InstanceIdentityStage,
    ) -> InstanceProcessStage:
        active_rollouts: set[str] = set()
        store = identity_stage.store
        adapter_results = identity_stage.adapter_results
        sessions_by_pid = identity_stage.sessions_by_pid
        rollout_by_pid = identity_stage.rollout_by_pid
        records = identity_stage.records
        names = identity_stage.names
        enriched: list[ProcessInfo] = []
        for process in processes:
            if process.role == "app-server" and not process.session_id:
                enriched.append(process)
                continue
            session_id = process.session_id or sessions_by_pid.get(process.pid, "")
            record = records.get(session_id)
            rollout_path = (
                Path(process.rollout_path) if process.rollout_path
                else rollout_by_pid.get(process.pid)
            )
            if session_id and record is None:
                thread_result = store.threads_result([session_id])
                adapter_results.append(thread_result)
                record = dict(thread_result.value or {}).get(session_id)
            if not rollout_path and record and record.rollout_path:
                rollout_path = Path(record.rollout_path)
            if not rollout_path:
                rollout_path, fallback_id = self._fallback_rollout(
                    process,
                    resolved.paths.sessions_dir,
                )
                session_id = session_id or fallback_id
                if session_id and record is None:
                    fallback_result = store.threads_result([session_id])
                    adapter_results.append(fallback_result)
                    if fallback_result.status in {
                        AdapterStatus.PRESENT,
                        AdapterStatus.INCOMPLETE,
                    }:
                        record = dict(fallback_result.value or {}).get(session_id)
            relation = process.thread_relation
            if rollout_path and not process.rollout_path:
                observed_id, observed_relation = self._rollout_header(rollout_path)
                if observed_id and observed_id != session_id:
                    session_id = observed_id
                    canonical_result = store.threads_result([session_id])
                    adapter_results.append(canonical_result)
                    record = dict(canonical_result.value or {}).get(session_id)
                if observed_id == session_id:
                    relation = observed_relation
            if record:
                relation = _merge_thread_relations(relation, record.relation)
            title = names.get(session_id, "") or (record.title if record else "")
            fallback_task = (record.preview or record.first_user_message) if record else ""
            task = self._latest_task(rollout_path) if rollout_path else ""
            session_identity = SessionIdentity(instance_identity, session_id)
            previous = self.live_sessions.get(session_identity)
            if previous and not relation.conflicting:
                old_relation = previous.process.thread_relation
                if old_relation.kind == "sidechat" or (
                    not old_relation.conflicting and not relation.parent_id
                ):
                    relation = _merge_thread_relations(relation, old_relation)
            process = replace(
                process,
                instance_identity=instance_identity,
                cwd=(record.cwd if record and record.cwd else process.cwd),
                session_id=session_id,
                thread_relation=relation,
                session_title=self._bounded(one_line(title), 120),
                current_task=self._bounded(one_line(task or fallback_task), 240),
                model=(
                    record.model
                    if record and record.model
                    else previous.process.model
                    if previous
                    else ""
                ),
                reasoning_effort=(
                    record.reasoning_effort
                    if record and record.reasoning_effort
                    else previous.process.reasoning_effort
                    if previous
                    else ""
                ),
                rollout_path=str(rollout_path or ""),
                activity=(
                    ProcessTreeActivity()
                    if process.shared_thread_owner
                    else self.process_activity.snapshot(process.identity)
                    if process.role == "session"
                    else process.activity
                ),
            )
            enriched.append(process)
            if process.rollout_path:
                active_rollouts.add(process.rollout_path)

        return InstanceProcessStage(
            store=store,
            adapter_results=adapter_results,
            processes=enriched,
            rollout_paths=active_rollouts,
            thread_ancestors=self._thread_ancestors(
                enriched, store, adapter_results, names,
                self.instance_templates.get(instance_identity),
            ),
        )

    @staticmethod
    def _thread_ancestors(
        processes: list[ProcessInfo],
        store: StateStore,
        adapter_results: list[AdapterResult],
        names: dict[str, str],
        previous: InstanceSnapshot | None,
    ) -> dict[str, ThreadAncestor]:
        seen = {process.session_id for process in processes}
        relations = [process.thread_relation for process in processes]
        ancestors: dict[str, ThreadAncestor] = {}
        # Resolve only ancestors of live candidates, even with an extensive history database.
        remaining = 256
        while remaining:
            pending = sorted({
                relation.parent_id
                for relation in relations
                if relation.parent_id and not relation.conflicting and relation.parent_id not in seen
            })[:remaining]
            if not pending:
                break
            seen.update(pending)
            remaining -= len(pending)
            result = store.threads_result(pending)
            adapter_results.append(result)
            records: dict[str, ThreadRecord] = result.value or {}
            ancestors.update({
                key: ThreadAncestor(record.relation, names.get(key) or record.title, record.cwd)
                for key, record in records.items()
            })
            if previous and result.status in {
                AdapterStatus.FAILED, AdapterStatus.INCOMPLETE, AdapterStatus.UNSUPPORTED,
            }:
                ancestors.update({
                    key: previous.thread_ancestors[key]
                    for key in pending if key not in records and key in previous.thread_ancestors
                })
            relations = [ancestors[key].relation for key in pending if key in ancestors]
        return ancestors
