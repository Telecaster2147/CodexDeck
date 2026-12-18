"""Paged history reconciliation and Home preservation."""

from __future__ import annotations

import json
import sqlite3

HISTORY_TABLES = {
    "thread_turns": ("turn_id",),
    "thread_items": ("turn_id", "item_id"),
    "thread_realtime_items": ("item_id",),
    "thread_history_projection_state": (),
}


def history_layout(db: sqlite3.Connection) -> dict[str, tuple[str, ...]]:
    return {table: tuple(row[1] for row in db.execute(f"PRAGMA table_info({table})"))
            for table in HISTORY_TABLES}


def history_snapshot(db, tid, layout):
    return {
        table: {
            tuple(row[fields.index(key)] for key in keys): tuple(row)
            for row in db.execute(f"SELECT {', '.join(fields)} FROM {table} WHERE thread_id=?", (tid,))
        }
        for table, keys in HISTORY_TABLES.items() if (fields := layout[table])
    }


def projection_position(snapshot, layout):
    table = "thread_history_projection_state"
    row = snapshot.get(table, {}).get(())
    if row is None:
        return None
    return tuple(row[layout[table].index(key)]
                 for key in ("next_rollout_byte_offset", "next_rollout_ordinal"))


TURN_COMPLETION_FIELDS = (
    "completed_at", "duration_ms", "final_agent_item_id",
    "rollout_end_ordinal", "rollout_end_byte_offset",
)


def extends_history(previous, incoming, layout):
    old_pos = projection_position(previous, layout)
    new_pos = projection_position(incoming, layout)
    for table, rows in previous.items():
        if table == "thread_history_projection_state":
            continue
        for key, row in rows.items():
            candidate = incoming.get(table, {}).get(key)
            if candidate == row:
                continue
            if table != "thread_turns" or candidate is None or not old_pos or not new_pos:
                return False
            old = dict(zip(layout[table], row))
            new = dict(zip(layout[table], candidate))
            if old["status"] != "inProgress" or new["status"] not in {"completed", "failed", "interrupted"}:
                return False
            allowed = {"status", *TURN_COMPLETION_FIELDS}
            if new["status"] == "failed":
                allowed.add("error_json")
                try:
                    error = json.loads(new.get("error_json"))
                except (TypeError, ValueError):
                    return False
                if not isinstance(error, dict) or not isinstance(error.get("message"), str) or not error["message"].strip():
                    return False
            changed = {name for name in old if old[name] != new[name]}
            if changed - allowed or any(
                old[name] is not None for name in changed - {"status"}
            ):
                return False
            end_offset, end_ordinal = new.get("rollout_end_byte_offset"), new.get("rollout_end_ordinal")
            if not (
                type(end_offset) is int and old_pos[0] < end_offset <= new_pos[0]
                and type(end_ordinal) is int and old_pos[1] <= end_ordinal < new_pos[1]
                and type(new.get("completed_at")) is int
            ):
                return False
            final_item = new.get("final_agent_item_id")
            if final_item is not None and (*key, final_item) not in incoming.get("thread_items", {}):
                return False
    return True
