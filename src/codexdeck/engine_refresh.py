"""Fast rollout-only snapshot refresh path."""

from __future__ import annotations

import time
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

from codexdeck.codex.ingress import MAX_INGRESS_PARSE_SECONDS
from codexdeck.codex.rollout import RolloutActivity
from codexdeck.immutable import freeze_value
from codexdeck.models import (
    InstanceSnapshot,
    MonitorSnapshot,
    NormalizedEvent,
    ProcessInfo,
    SessionHealth,
)
from codexdeck.temporal import apply_temporal_completeness, build_temporal_cut


class FastRefreshMixin:
    """Refresh known rollout streams without running full host collectors."""

    interval: float
    rollouts: Any
    terminals: Any
    machine: Any
    live_sessions: dict[Any, SessionHealth]
    _rollout_activity_value: Any
    _with_compact_config: Any
    _evidence_coverage: Any
    _observation_pulse: Any
    _attach_terminal_snapshot: Any
    _attach_ingress_diagnosis: Any
    _merge_protocol_capabilities: Any

    def refresh_events(self, snapshot: MonitorSnapshot) -> MonitorSnapshot:
        """Refresh active rollout events without resampling processes or sockets."""

        started = time.monotonic()
        # Give every stream a slice, including a newly active one behind a
        # backlogged session. Unused time is available to later streams.
        remaining = MAX_INGRESS_PARSE_SECONDS
        streams = sum(
            len({(p.session_id, p.rollout_path) for p in instance.processes if p.rollout_path})
            for instance in snapshot.instances
        )
        refreshed_instances: list[InstanceSnapshot] = []
        changed = False
        for instance in snapshot.instances:
            paths_by_session: dict[str, set[str]] = {}
            for candidate in instance.processes:
                if candidate.rollout_path:
                    paths_by_session.setdefault(candidate.session_id, set()).add(
                        candidate.rollout_path
                    )
            instance_changed = False
            refreshed_sessions: list[SessionHealth] = []
            refreshed_processes: dict[tuple[str, str], ProcessInfo] = {}
            rollout_paths: set[str] = set()
            rollout_activity_values: list[dict[str, object]] = []
            for session in instance.sessions:
                process = session.process
                if session.process_exited:
                    refreshed_sessions.append(session)
                    continue
                rollout_activity = RolloutActivity(process.rollout_path, time.time())
                rollout_events: tuple[NormalizedEvent, ...] = ()
                terminal_changed = False
                key = session.session_identity
                source_paths = paths_by_session.get(session.session_id, set())
                if process.rollout_path:
                    source_paths.add(process.rollout_path)
                activities = []
                for source_path in sorted(source_paths):
                    rollout_paths.add(source_path)
                    rollout_result = self.rollouts.read_with_activity(
                        Path(source_path),
                        allow_terminal_metadata_backfill=False,
                        parse_budget_seconds=remaining / max(1, streams),
                    )
                    streams -= 1
                    remaining = max(0.0, remaining - rollout_result.activity.parse_duration_seconds)
                    activities.append(rollout_result.activity)
                    rollout_events += rollout_result.events
                    terminal_changed |= self.terminals.apply(key, rollout_result.terminal_updates)
                if activities:
                    rollout_activity = max(activities, key=lambda activity: (
                        activity.changed, activity.last_growth_at or 0.0, activity.observed_at,
                    ))
                rollout_activity_values.extend(
                    self._rollout_activity_value(activity)
                    for activity in activities or [rollout_activity]
                )
                incoming = list(rollout_events)
                if incoming or rollout_activity.changed or terminal_changed:
                    changed = True
                    instance_changed = True
                    incoming = self._with_compact_config(
                        incoming,
                        instance.auto_compact_token_limit,
                        instance.auto_compact_token_limit_scope,
                    )
                    self.machine.update_coverage(
                        key,
                        self._evidence_coverage(
                            [rollout_activity],
                            bootstrap_truncated=self.rollouts.has_truncated_context(
                                {process.rollout_path} if process.rollout_path else set()
                            ),
                        ),
                    )
                    self.machine.ingest(key, incoming)
                    observation = self._observation_pulse(
                        session,
                        process,
                        incoming,
                        rollout_activity,
                        session.network,
                        None,
                        full_sample=False,
                    )
                    session = self.machine.derive(
                        key,
                        process,
                        session.network,
                        observation=observation,
                    )
                    if (
                        session.observation.last_evidence_at is not None
                        and session.observation.last_evidence_at
                        > (self.live_sessions.get(key, session).observation.last_evidence_at or 0.0)
                    ):
                        self.machine.observe_compaction(
                            key,
                            timestamp=session.observation.last_evidence_at,
                            source=session.observation.last_evidence_source or "observation",
                            detail=session.observation.last_evidence_detail,
                        )
                        session = self.machine.derive(
                            key,
                            process,
                            session.network,
                            observation=observation,
                        )
                    self.live_sessions[key] = session
                if incoming or rollout_activity.changed or terminal_changed:
                    session = self._attach_terminal_snapshot(session, key)
                    session = self._attach_ingress_diagnosis(session, rollout_activity)
                refreshed_sessions.append(session)
                refreshed_processes[(process.stable_key, process.session_id)] = session.process

            if not instance_changed:
                refreshed_instances.append(instance)
                continue
            processes = [
                replace(
                    refreshed_processes[(process.stable_key, process.session_id)],
                    rollout_path=process.rollout_path,
                ) if (process.stable_key, process.session_id) in refreshed_processes else process
                for process in instance.processes
            ]
            refreshed_instances.append(
                replace(
                    instance,
                    protocol_capabilities=self._merge_protocol_capabilities(refreshed_sessions),
                    unknown_event_types=self.rollouts.unknown_counts(rollout_paths),
                    protocol_shape_families=self.rollouts.shape_counts(rollout_paths),
                    protocol_family_counters=self.rollouts.family_counter_summary(rollout_paths),
                    observed_codex_versions=self.rollouts.version_counts(rollout_paths),
                    rollout_context_truncated=(self.rollouts.has_truncated_context(rollout_paths)),
                    rollout_activity=rollout_activity_values,
                    processes=processes,
                    sessions=refreshed_sessions,
                )
            )

        diagnostics = list(snapshot.diagnostics)
        if not changed:
            return snapshot
        completed_at = time.time()
        temporal = build_temporal_cut(
            refreshed_instances,
            snapshot.collector_health,
            now=completed_at,
            interval=self.interval,
            generation=snapshot.temporal.sample_generation + 1,
            previous=snapshot.temporal,
            fast=True,
        )
        refreshed_instances = apply_temporal_completeness(refreshed_instances, temporal)
        return freeze_value(
            replace(
                snapshot,
                generated_at=datetime.now().astimezone().isoformat(timespec="seconds"),
                instances=refreshed_instances,
                collection_duration_seconds=time.monotonic() - started,
                diagnostics=diagnostics,
                temporal=temporal,
            )
        )
