"""Thread lineage metadata shared by Codex adapters and snapshot consumers."""

from __future__ import annotations

from dataclasses import dataclass


def is_guardian_review(thread_source: object, source: object) -> bool:
    if thread_source == "guardian_review":
        return True
    subagent = source.get("subagent") if isinstance(source, dict) else None
    return isinstance(subagent, dict) and subagent.get("other") == "guardian"


@dataclass(frozen=True)
class ThreadRelation:
    root_id: str = ""
    parent_id: str = ""
    kind: str = ""
    conflicting: bool = False
    nickname: str = ""


@dataclass(frozen=True)
class ThreadAncestor:
    relation: ThreadRelation
    title: str = ""
    cwd: str = ""
