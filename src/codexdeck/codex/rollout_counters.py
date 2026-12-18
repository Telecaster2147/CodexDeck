"""Bounded protocol family counters for active rollout paths."""

from __future__ import annotations

from collections import Counter

from codexdeck.codex.protocol_families import MAX_PROTOCOL_FAMILY_COUNTERS, BoundedFamilyCounter


class RolloutCountersMixin:
    """Bounded protocol family counters for active rollout paths."""

    unknown_types: dict[str, BoundedFamilyCounter]
    shape_types: dict[str, BoundedFamilyCounter]
    codex_versions: dict[str, BoundedFamilyCounter]

    def unknown_counts(self, paths: set[str]) -> dict[str, int]:
        total: Counter[str] = Counter()
        for path in paths:
            counter = self.unknown_types.get(path)
            if counter is not None:
                total.update(counter.snapshot())
        return dict(sorted(total.items()))

    def shape_counts(self, paths: set[str]) -> dict[str, int]:
        total: Counter[str] = Counter()
        for path in paths:
            counter = self.shape_types.get(path)
            if counter is not None:
                total.update(counter.snapshot())
        return dict(sorted(total.items()))

    def version_counts(self, paths: set[str]) -> dict[str, int]:
        total: Counter[str] = Counter()
        for path in paths:
            counter = self.codex_versions.get(path)
            if counter is not None:
                total.update(counter.snapshot())
        return dict(sorted(total.items()))

    def family_counter_summary(self, paths: set[str]) -> dict[str, int]:
        unknown = [counter for path, counter in self.unknown_types.items() if path in paths]
        shapes = [counter for path, counter in self.shape_types.items() if path in paths]
        return {
            "max_families_per_path": MAX_PROTOCOL_FAMILY_COUNTERS,
            "unknown_total": sum(counter.total for counter in unknown),
            "unknown_other": sum(
                counter.total - sum(counter.counts.values()) for counter in unknown
            ),
            "unknown_dropped_family_count": sum(
                counter.dropped_family_count for counter in unknown
            ),
            "shape_total": sum(counter.total for counter in shapes),
            "shape_other": sum(counter.total - sum(counter.counts.values()) for counter in shapes),
            "shape_dropped_family_count": sum(counter.dropped_family_count for counter in shapes),
        }
