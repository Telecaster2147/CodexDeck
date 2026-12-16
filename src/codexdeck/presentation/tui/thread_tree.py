"""Project confirmed Codex thread relations into a navigation forest."""

from __future__ import annotations

from dataclasses import dataclass

from codexdeck.codex.thread_relations import ThreadRelation
from codexdeck.models import InstanceSnapshot, MonitorSnapshot, SessionHealth


@dataclass
class ThreadTree:
    parents: dict[str, str]
    hidden: set[str]
    subagents: set[str]

    @classmethod
    def from_instance(cls, instance: InstanceSnapshot) -> ThreadTree:
        relations = {
            thread_id: ancestor.relation
            for thread_id, ancestor in instance.thread_ancestors.items()
        }
        relations.update({
            session.session_id: session.process.thread_relation for session in instance.sessions
        })
        hidden = {
            key for key, relation in relations.items()
            if relation.kind in {"sidechat", "guardian_review"}
        }

        # Only a spawn event can supply a missing creation edge.
        spawns: dict[str, set[str]] = {}
        for session in instance.sessions:
            for event in session.events:
                if event.kind != "AGENT_SPAWNED":
                    continue
                receivers = event.metadata.get("receiver_thread_ids")
                if not isinstance(receivers, (list, tuple)):
                    continue
                parent_id = str(event.metadata.get("sender_thread_id") or session.session_id)
                for child_id in receivers:
                    if isinstance(child_id, str) and child_id in relations and child_id != parent_id:
                        spawns.setdefault(child_id, set()).add(parent_id)
        for child_id, candidates in spawns.items():
            relation = relations[child_id]
            if child_id in hidden or relation.conflicting or relation.parent_id:
                continue
            parent_id = next(iter(candidates)) if len(candidates) == 1 else ""
            relations[child_id] = ThreadRelation(
                relation.root_id, parent_id, "subagent", len(candidates) > 1,
            )

        parents = {
            thread_id: relation.parent_id
            for thread_id, relation in relations.items()
            if relation.kind == "subagent" and not relation.conflicting
            and relation.parent_id in relations
        }
        invalid: set[str] = set()
        for key in parents:
            chain: set[str] = set()
            cursor = key
            while cursor in parents and cursor not in chain:
                chain.add(cursor)
                cursor = parents[cursor]
            if cursor in chain:
                invalid.update(chain)
            elif cursor in hidden:
                hidden.update(chain)
        return cls(
            {key: parent for key, parent in parents.items() if key not in invalid},
            hidden,
            {key for key, relation in relations.items() if relation.kind == "subagent"},
        )

    def ancestors_of(self, thread_id: str) -> list[str]:
        ancestors = []
        while thread_id in self.parents:
            thread_id = self.parents[thread_id]
            ancestors.append(thread_id)
        return ancestors


def dashboard_sessions(snapshot: MonitorSnapshot) -> list[SessionHealth]:
    sessions: list[SessionHealth] = []
    for instance in snapshot.instances:
        tree = ThreadTree.from_instance(instance)
        sessions.extend(
            session for session in instance.sessions if session.session_id not in tree.hidden
        )
    return sessions
