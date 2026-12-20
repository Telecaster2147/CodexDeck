"""Event groups used for turn boundaries and evidence retention."""

from __future__ import annotations

PROGRESS_KINDS = {
    "RESPONSE_STARTED",
    "MODEL_PROGRESS",
    "REASONING_SUMMARY",
    "PLAN_UPDATED",
    "TOOL_RUNNING",
    "TOOL_COMPLETED",
    "FILE_CHANGE_APPLIED",
    "FILE_CHANGE_FAILED",
    "COMPACTING",
    "COMPACT_COMPLETED",
    "TURN_COMPLETED",
    "TURN_FAILED",
    "TURN_ABORTED",
}


TERMINAL_KINDS = {"TURN_COMPLETED", "TURN_FAILED", "TURN_ABORTED"}


ACTIVE_TURN_KINDS = {
    "COMPACT_REQUESTED",
    "REQUEST_SENT",
    "RESPONSE_STARTED",
    "MODEL_PROGRESS",
    "REASONING_SUMMARY",
    "PLAN_UPDATED",
    "TOOL_RUNNING",
    "TOOL_COMPLETED",
    "FILE_CHANGE_APPLIED",
    "FILE_CHANGE_FAILED",
    "COMPACTING",
    "COMPACT_COMPLETED",
}


CURRENT_TURN_KINDS = ACTIVE_TURN_KINDS | {"ACTION_REQUIRED"}


LIFECYCLE_PHASE_KINDS = ACTIVE_TURN_KINDS | TERMINAL_KINDS | {"TURN_STARTED"}


DISPLAY_PHASE_KINDS = LIFECYCLE_PHASE_KINDS | {
    "RECONNECTING",
    "TRANSPORT_FALLBACK",
    "RECOVERED",
    "PROCESS_RESUMED",
}


ATTENTION_CLEAR_KINDS = PROGRESS_KINDS | {
    "ACTION_RESOLVED",
    "TURN_STARTED",
    "ITEM_COMPLETED",
    "PROCESS_EXITED",
    "SESSION_CLOSED",
}


AXIS_BASELINE_KINDS = {
    "model_config": {"MODEL_CONFIG"},
    "lifecycle": set(LIFECYCLE_PHASE_KINDS)
    | {"PROCESS_RESUMED", "PROCESS_EXITED", "SESSION_CLOSED"},
    "attention": {"ACTION_REQUIRED"} | set(ATTENTION_CLEAR_KINDS),
    "failure_recovery": {
        "TURN_STARTED",
        "TURN_FAILED",
        "COMPACT_FAILED",
        "RECONNECTING",
        "TRANSPORT_FALLBACK",
        "RECOVERED",
        "PROCESS_RESUMED",
        "PROCESS_EXITED",
        "SESSION_CLOSED",
    }
    | set(PROGRESS_KINDS),
    "terminal_ownership": {
        "TOOL_COMPLETED",
        *TERMINAL_KINDS,
        "PROCESS_EXITED",
        "SESSION_CLOSED",
    },
}


NON_SEMANTIC_KINDS = {
    "KEEPALIVE",
    "TOKEN_USAGE",
    "RATE_LIMIT",
    "MODEL_CONFIG",
    "UNPARSED_PAYLOAD",
}


CLOCK_CLEAR_KINDS = (ATTENTION_CLEAR_KINDS - {"TURN_FAILED", "FILE_CHANGE_FAILED"}) | {
    "COMPACT_COMPLETED",
}


CLOCK_POLICIES = {
    "rollout": (5.0, 2.0, "codex_process_wall_clock"),
    "log": (120.0, 120.0, "sqlite_log_wall_clock"),
    "sse": (120.0, 120.0, "sqlite_sse_wall_clock"),
    "process": (2.0, 1.0, "observer_process_wall_clock"),
    "detector": (2.0, 1.0, "observer_wall_clock"),
}
