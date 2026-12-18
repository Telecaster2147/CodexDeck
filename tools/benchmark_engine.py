"""Synthetic shared app-server with production engine and sampling coordinator."""
from __future__ import annotations

import json
import statistics
import time
import tracemalloc
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from codexdeck.codex.processes import DiscoveryResult
from codexdeck.engine import MonitorEngine
from codexdeck.models import ProcessTreeActivity
from codexdeck.presentation.tui.sampling import SamplingCoordinator
from tests.test_engine import (
    FakeDiscovery,
    FakeSockets,
    FixedProcessActivity,
    SwitchingRolloutProc,
    create_instance,
)


def _append(paths: list[Path], index: int) -> None:
    record = json.dumps({
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "type": "response_item",
        "payload": {"type": "reasoning", "summary": [
            {"type": "summary_text", "text": f"benchmark progress {index}"},
        ]},
    }) + "\n"
    for path in paths:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(record)


def _fixture(root: Path, count: int, history: int) -> tuple[MonitorEngine, list[Path]]:
    instance, process = create_instance(root, 101, "session-0", False)
    first = instance.paths.sessions_dir / "rollout-session-0.jsonl"
    base = first.read_text(encoding="utf-8")
    paths = [first]
    for index in range(1, count):
        path = first.with_name(f"rollout-session-{index}.jsonl")
        path.write_text(base.replace("session-0", f"session-{index}"), encoding="utf-8")
        paths.append(path)
    for index in range(history):
        _append(paths, index)
    process = replace(process, role="app-server", args="codex app-server")
    proc = SwitchingRolloutProc(paths)
    proc.root = root / "proc"
    return MonitorEngine(
        2.0, 30, 900,
        discovery=FakeDiscovery(DiscoveryResult([process], {instance.instance_id: instance})),
        sockets=FakeSockets([{}]), proc=proc,
        process_activity=FixedProcessActivity(ProcessTreeActivity()),
    ), paths


def _percentiles(durations: list[float]) -> dict[str, float]:
    ordered = sorted(durations)
    return {
        "p50_seconds": statistics.median(ordered),
        "p95_seconds": ordered[(95 * len(ordered) + 99) // 100 - 1],
        "p99_seconds": ordered[(99 * len(ordered) + 99) // 100 - 1],
    }


def engine_benchmark(root: Path, count: int = 20, history: int = 450,
                     repetitions: int = 25) -> dict[str, object]:
    engine, paths = _fixture(root / "runtime", count, history)
    with closing(engine):
        started = time.perf_counter()
        snapshot = engine.prepare_initial_snapshot()
        cold_seconds = time.perf_counter() - started
        assert len(snapshot.sessions) == count
        results = {}
        for scenario in ("full", "idle", "single", "all"):
            durations = []
            for index in range(repetitions):
                changed = paths[:1] if scenario == "single" else paths if scenario == "all" else []
                text_index = history + index + (repetitions if scenario == "all" else 0)
                _append(changed, text_index)
                before = snapshot
                started = time.perf_counter()
                snapshot = engine.sample() if scenario == "full" else engine.refresh_events(snapshot)
                durations.append(time.perf_counter() - started)
                assert len(snapshot.sessions) == count
                if scenario == "idle":
                    assert snapshot is before
                if changed:
                    assert snapshot is not before
                    visible = {session.session_id for session in snapshot.sessions if any(
                        event.detail == f"benchmark progress {text_index}" for event in session.events
                    )}
                    assert visible == {path.stem.removeprefix("rollout-") for path in changed}
            results[scenario] = _percentiles(durations)
    traced_engine, _ = _fixture(root / "memory", count, history)
    tracemalloc.start()
    started = time.perf_counter()
    try:
        traced_engine.prepare_initial_snapshot()
        traced_seconds = time.perf_counter() - started
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
        traced_engine.close()
    return {
        "sessions": count, "initial_reasoning_records": history, "repetitions": repetitions,
        "cold_seconds": cold_seconds, "scenarios": results,
        "all_p95_seconds": results["all"]["p95_seconds"],
        "full_p95_seconds": results["full"]["p95_seconds"],
        "tracemalloc_cold_seconds": traced_seconds, "tracemalloc_peak_mib": peak / (1024 * 1024),
    }


def scheduler_benchmark(root: Path, *, count: int = 20, ticks: int = 35) -> dict[str, object]:
    engine, paths = _fixture(root, count, 50)
    with closing(engine):
        snapshot = engine.prepare_initial_snapshot()
        anchor = time.monotonic()
        coordinator = SamplingCoordinator.starting_at(engine.interval, anchor)
        coordinator.begin_initial(anchor)
        coordinator.finish(anchor)
        durations = []
        full_samples = 0
        ages = []
        pending = None
        with ThreadPoolExecutor(max_workers=1) as executor:
            for index in range(ticks):
                deadline = anchor + index * coordinator.fast_interval
                if pending is not None:
                    # Completion is delivered before the next timer callback when ready.
                    try:
                        snapshot = pending.result(timeout=max(0.0, deadline - time.monotonic()))
                    except TimeoutError:
                        pass
                    else:
                        completed = time.monotonic()
                        ages.append(coordinator.summary(completed).snapshot_age_seconds)
                        coordinator.finish(completed)
                        durations.append(coordinator.duration_seconds)
                        pending = None
                time.sleep(max(0.0, deadline - time.monotonic()))
                now = time.monotonic()
                ages.append(coordinator.summary(now).snapshot_age_seconds)
                full = coordinator.begin_due(now)
                if full is not None:
                    _append(paths, index + 50)
                    full_samples += int(full)
                    pending = executor.submit(engine.sample if full else engine.refresh_events,
                                              *(() if full else (snapshot,)))
            if pending is not None:
                snapshot = pending.result()
                completed = time.monotonic()
                ages.append(coordinator.summary(completed).snapshot_age_seconds)
                coordinator.finish(completed)
                durations.append(coordinator.duration_seconds)
    assert len(snapshot.sessions) == count
    assert len(durations) + coordinator.skipped_ticks == ticks
    return {
        **_percentiles(durations), "ticks": ticks, "completed_samples": len(durations),
        "full_samples": full_samples, "skipped_ticks": coordinator.skipped_ticks,
        "coalesced_ticks": coordinator.coalesced_ticks, "snapshot_age_seconds": max(ages),
    }
