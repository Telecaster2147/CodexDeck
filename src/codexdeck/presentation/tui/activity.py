"""Activity projection and rendering for the Textual inspector."""

from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime
from typing import Any, cast

from rich.table import Table
from rich.text import Text

from codexdeck.codex.event_metadata import comparable_context_scope, token_count
from codexdeck.models import FailureInfo, NormalizedEvent, SessionHealth
from codexdeck.presentation.tui.display_text import readable_detail, reconnect_detail
from codexdeck.presentation.tui.i18n import (
    t,
    translate_domain_text,
    translate_reconnect_detail,
)
from codexdeck.presentation.tui.theme import STATE_COLORS
from codexdeck.utils import operator_text


def _tool_name_is_fallback(metadata: dict[str, object]) -> bool:
    name = str(metadata.get("display_name") or "")
    return bool(
        metadata.get("display_name_is_fallback")
        or name.endswith("_output")
        or "tool_call_output" in name
    )


def event_severity(
    kind: str, colors: Mapping[str, str] = STATE_COLORS,
) -> tuple[str, str]:
    if kind in {
        "TURN_FAILED",
        "COMPACT_FAILED",
        "OPERATION_ERROR",
        "FILE_CHANGE_FAILED",
        "ALERT_ESCALATED",
    }:
        return "ERR", colors["error"]
    if kind in {
        "WARNING",
        "RECONNECTING",
        "TRANSPORT_FALLBACK",
        "TURN_ABORTED",
        "COMPACT_ABORTED",
        "ALERT_OPENED",
        "ACTION_REQUIRED",
        "COMPACT_REQUESTED",
        "UNPARSED_PAYLOAD",
    }:
        return "WARN", colors["warning"]
    if kind in {
        "RECOVERED",
        "TURN_COMPLETED",
        "TOOL_COMPLETED",
        "COMPACT_COMPLETED",
        "ALERT_RESOLVED",
    }:
        return "OK", colors["success"]
    return "INFO", colors["muted"]


def timeline_entries(
    session: SessionHealth,
    auto_compact_token_limit: int | None = None,
    *,
    auto_compact_token_limit_scope: str = "",
    language: str = "zh",
) -> list[object]:
    tools = {item.call_id: item for item in session.tool_executions}
    tool_starts = {
        str(event.metadata.get("call_id")): event
        for event in session.events
        if event.kind == "TOOL_RUNNING" and event.metadata.get("call_id")
    }
    entries: list[object] = []
    hidden = {
        "MODEL_CONFIG",
        "KEEPALIVE",
        "TOKEN_USAGE",
        "RATE_LIMIT",
        "ITEM_STARTED",
        "ITEM_COMPLETED",
        "COMPACT_CANDIDATE",
        "COMPACT_PROGRESS",
        "REASONING_SUMMARY",
        "MODEL_PROGRESS",
    }
    for event in session.events:
        if event.kind in hidden:
            continue
        call_id = str(event.metadata.get("call_id") or "")
        tool = tools.get(call_id)
        start = tool_starts.get(call_id)
        if event.kind in {"TOOL_RUNNING", "TOOL_COMPLETED"} and (tool or start):
            start_metadata = start.metadata if start else {}
            fallback_name = _tool_name_is_fallback(event.metadata)

            def resolved(
                name: str,
                summary_value: object = "",
                *,
                current_event: NormalizedEvent = event,
                current_fallback_name: bool = fallback_name,
                current_start_metadata: dict[str, object] = start_metadata,
            ) -> object:
                if summary_value not in (None, "", (), []):
                    return summary_value
                current = current_event.metadata.get(name)
                if (
                    name in {"category", "display_name", "tool_name"}
                    and current_fallback_name
                ):
                    current = None
                return current or current_start_metadata.get(name)

            metadata = {
                **event.metadata,
                "category": resolved("category", tool.category if tool else ""),
                "display_name": resolved("display_name", tool.display_name if tool else ""),
                "tool_name": resolved("tool_name", tool.tool_name if tool else ""),
                "command": resolved("command", tool.command if tool else ""),
                "cwd": resolved("cwd", tool.cwd if tool else ""),
                "arguments": resolved("arguments", tool.arguments if tool else ""),
                "output": resolved("output", tool.output if tool else ""),
                "files": resolved("files", list(tool.files) if tool else []),
                "nested_tools": resolved("nested_tools"),
            }
            detail = event.detail
            if not detail or _tool_name_is_fallback({"display_name": detail}):
                detail = str(metadata.get("display_name") or metadata.get("tool_name") or "")
            event = replace(event, detail=detail, metadata=metadata)
        if event.kind.startswith("COMPACT") and auto_compact_token_limit:
            event = replace(
                event,
                metadata={
                    **event.metadata,
                    "auto_compact_token_limit": event.metadata.get(
                        "auto_compact_token_limit", auto_compact_token_limit,
                    ),
                    "auto_compact_token_limit_scope": event.metadata.get(
                        "auto_compact_token_limit_scope", auto_compact_token_limit_scope,
                    ),
                },
            )
        entries.append(event)
    visible_compactions = {
        (event.kind, event.timestamp)
        for event in session.events
        if event.kind
        in {
            "COMPACT_REQUESTED",
            "COMPACTING",
            "COMPACT_COMPLETED",
            "COMPACT_FAILED",
            "COMPACT_ABORTED",
        }
    }
    for compact in session.compactions:
        metadata = {
            "trigger": compact.trigger,
            "context_tokens": compact.context_tokens,
            "context_tokens_after": compact.context_tokens_after,
            "context_window": compact.context_window,
            # Historical summaries have no scope. Never apply today's config to them.
            "auto_compact_token_limit": compact.auto_compact_token_limit,
            "auto_compact_token_limit_scope": None,
            "historical_summary": True,
            "operation_id": compact.operation_id,
            "status": compact.status,
            "source": compact.source,
            "confidence": compact.confidence.value,
            "reconstructed": compact.reconstructed,
        }
        trigger = (
            t("activity.trigger_manual", language)
            if compact.trigger == "manual"
            else t("activity.trigger_auto", language)
        )
        compact_detail = t("activity.compact_detail", language, trigger=trigger)
        compact_edges = (
            (compact.requested_at, "COMPACT_REQUESTED", t("activity.compact_requested", language), compact_detail),
            (compact.started_at, "COMPACTING", t("activity.compact_started", language), compact_detail),
            (compact.completed_at, "COMPACT_COMPLETED", t("activity.compact_completed", language), compact_detail),
            (
                compact.failed_at,
                "COMPACT_FAILED",
                t("activity.compact_failed", language),
                compact.failure.message if compact.failure else trigger,
            ),
            (compact.aborted_at, "COMPACT_ABORTED", t("activity.compact_aborted", language), trigger),
        )
        for timestamp, kind, summary, detail_value in compact_edges:
            if timestamp is not None and (kind, timestamp) not in visible_compactions:
                entries.append(
                    {
                        "timestamp": timestamp,
                        "kind": kind,
                        "summary": summary,
                        "detail": detail_value,
                        "turn_id": compact.turn_id,
                        "metadata": metadata,
                    }
                )
    failure = session.current_failure
    if failure and not any(_matches_failure(entry, failure) for entry in entries):
        entries.append(
            {
                "timestamp": failure.timestamp or time.time(),
                "kind": "TURN_FAILED",
                "summary": t("activity.turn_failed", language),
                "detail": failure.message,
                "failure": failure,
                "turn_id": failure.turn_id,
            }
        )
    entries = sorted(entries, key=lambda item: _float_value(_value(item, "timestamp", 0)))
    folded: list[object] = []
    pending_tools: dict[str, object] = {}
    for entry in entries:
        kind = str(_value(entry, "kind", ""))
        raw_metadata = _value(entry, "metadata", {})
        metadata = cast(dict[str, Any], raw_metadata) if isinstance(raw_metadata, dict) else {}
        call_id = str(metadata.get("call_id") or "")
        if kind == "TOOL_RUNNING" and call_id:
            pending_tools[call_id] = entry
            continue
        if kind == "TOOL_COMPLETED" and call_id in pending_tools:
            started = pending_tools.pop(call_id)
            duration = _float_value(_value(entry, "timestamp", 0)) - _float_value(
                _value(started, "timestamp", 0)
            )
            if hasattr(entry, "metadata"):
                entry = replace(
                    cast(Any, entry),
                    metadata={
                        **metadata,
                        "duration_seconds": metadata.get("duration_seconds") or max(0.0, duration),
                    },
                )
        folded.append(entry)
    folded.extend(pending_tools.values())
    return sorted(folded, key=lambda item: _float_value(_value(item, "timestamp", 0)))


def _value(item: object, name: str, default: object = "") -> object:
    if isinstance(item, dict):
        return item.get(name, default)
    value = getattr(item, name, None)
    return default if value is None else value


def _float_value(value: object) -> float:
    return float(value) if isinstance(value, (int, float, str)) else 0.0


def _matches_failure(event: object, failure: object) -> bool:
    if _value(event, "kind") != "TURN_FAILED":
        return False
    event_failure = _value(event, "failure", None)
    event_turn = str(_value(event, "turn_id", "") or _value(event_failure, "turn_id", ""))
    failure_turn = str(_value(failure, "turn_id", ""))
    if failure_turn and event_turn == failure_turn:
        return True
    return bool(
        event_failure
        and _value(event_failure, "timestamp", 0) == _value(failure, "timestamp", 0)
        and _value(event_failure, "message", "") == _value(failure, "message", "")
    )


def _timeline_signature(event: object) -> tuple[object, ...]:
    failure = _value(event, "failure", None)
    metadata = _value(event, "metadata", {})
    metadata = metadata if isinstance(metadata, dict) else {}
    return (
        _value(event, "timestamp", 0),
        _value(event, "kind", ""),
        _value(event, "summary", ""),
        _value(event, "detail", ""),
        _value(event, "turn_id", ""),
        metadata.get("context_tokens"),
        metadata.get("context_window"),
        metadata.get("auto_compact_token_limit"),
        metadata.get("auto_compact_token_limit_scope"),
        metadata.get("command", ""),
        metadata.get("cwd", ""),
        tuple(metadata.get("files", ()) or ()),
        metadata.get("arguments", ""),
        metadata.get("output", ""),
        _value(failure, "timestamp", 0),
        _value(failure, "message", ""),
    )


def _trace_tag(kind: str, metadata: dict[str, object], language: str = "zh") -> str:
    name = " ".join(str(metadata.get(key) or "") for key in ("tool_name", "display_name")).lower()
    category = str(metadata.get("category") or "").lower()
    raw_nested_tools = metadata.get("nested_tools")
    nested_tools = (
        [str(item) for item in raw_nested_tools]
        if isinstance(raw_nested_tools, (list, tuple))
        else []
    )
    if kind == "ACTION_REQUIRED":
        return t("activity.tag_action", language)
    if kind == "UNPARSED_PAYLOAD":
        return t("activity.tag_note", language)
    if kind == "REASONING_SUMMARY":
        return t("activity.tag_think", language)
    if kind == "PLAN_UPDATED" or "update_plan" in name:
        return t("activity.tag_plan", language)
    if kind.startswith("FILE_CHANGE") or "apply_patch" in name or metadata.get("files"):
        return t("activity.tag_write", language)
    if kind in {"COMPACTING", "COMPACT_COMPLETED", "COMPACT_REQUESTED", "COMPACT_FAILED", "COMPACT_ABORTED"}:
        return t("activity.tag_compact", language)
    if kind in {"TOOL_RUNNING", "TOOL_COMPLETED"}:
        if "update_plan" in nested_tools and not metadata.get("command"):
            return t("activity.tag_plan", language)
        if "mcp" in category or metadata.get("server"):
            return t("activity.tag_mcp", language)
        if metadata.get("command") or "shell" in category or name == "exec":
            return t("activity.tag_cmd", language)
        if "web" in category or "search" in name:
            return t("activity.tag_web", language)
        return t("activity.tag_tool", language)
    if kind.startswith("AGENT_"):
        return t("activity.tag_agent", language)
    if kind == "MODEL_PROGRESS":
        return t("activity.tag_model", language)
    return t("activity.tag_event", language)


def _trace_excerpt(
    value: object,
    *,
    max_lines: int = 6,
    max_chars: int = 900,
    language: str = "zh",
) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    lines = text.splitlines()
    clipped = "\n".join(lines[:max_lines])
    if len(lines) > max_lines:
        clipped += "\n" + t("activity.more_lines", language, count=len(lines) - max_lines)
    if len(clipped) > max_chars:
        clipped = clipped[: max_chars - 1] + "…"
    return clipped


PLAN_MARKERS = {"completed": "✓", "in_progress": "→", "pending": "○"}


def _looks_serialized(value: object) -> bool:
    text = str(value or "").strip()
    return bool(text[:1] in '[{"' or text.startswith("```") or "tools." in text or "await " in text)


def _add_timeline_details(
    table: Table,
    kind: str,
    metadata: dict[str, object],
    colors: Mapping[str, str],
    language: str,
) -> None:
    def add_detail(label_key: str, value: object, style: str = "") -> None:
        label = t(label_key, language)
        content = value if isinstance(value, Text) else Text(
            operator_text(value, max_cells=240), style=style or colors["muted"]
        )
        table.add_row(
            "",
            Text(" │ ", style=colors["muted"]),
            Text(label, style=colors["muted"]),
            content,
        )

    command = _trace_excerpt(metadata.get("command"), max_lines=4, max_chars=700, language=language)
    tool_name = readable_detail(metadata.get("tool_name"))
    cwd = str(metadata.get("cwd") or "")
    raw_files = metadata.get("files")
    files = [str(path) for path in raw_files] if isinstance(raw_files, (list, tuple)) else []
    raw_nested_tools = metadata.get("nested_tools")
    nested_tools = (
        [str(name) for name in raw_nested_tools if name]
        if isinstance(raw_nested_tools, (list, tuple))
        else []
    )
    if tool_name:
        add_detail("activity.label_tool", tool_name)
    if command:
        add_detail("activity.label_cmd", f"$ {command}", colors["text"])
    if cwd:
        add_detail("activity.label_cwd", cwd)
    if files:
        change_types = metadata.get("change_types")
        change_types = change_types if isinstance(change_types, dict) else {}
        for path in files[:6]:
            operation = str(change_types.get(path) or "pending").upper()
            add_detail("activity.label_file", f"{operation:<7}  {path}")
        if len(files) > 6:
            add_detail("activity.label_file", t("activity.more_files", language, count=len(files) - 6))
    if nested_tools:
        add_detail("activity.label_calls", ", ".join(nested_tools[:6]))
    if metadata.get("background_running"):
        cell_id = str(metadata.get("background_cell_id") or "?")
        waited = metadata.get("background_wait_seconds")
        parts = [f"cell {cell_id}"]
        if isinstance(waited, (int, float)):
            parts.append(t("activity.wait_seconds", language, seconds=float(waited)))
        parts.append(
            t("activity.output_empty", language)
            if metadata.get("background_output_empty")
            else t("activity.output_new", language)
        )
        add_detail("activity.label_task", " · ".join(parts), colors["warning"])
    if kind in {
        "COMPACT_REQUESTED",
        "COMPACTING",
        "COMPACT_COMPLETED",
        "COMPACT_FAILED",
        "COMPACT_ABORTED",
    }:
        context_tokens = token_count(metadata.get("context_tokens"))
        context_window = token_count(metadata.get("context_window"))
        if context_tokens is not None and context_window:
            ratio = float(context_tokens) / float(context_window)
            add_detail(
                "activity.label_context",
                f"{int(context_tokens):,} / {int(context_window):,} · {ratio:.1%}",
                colors["muted"],
            )
        auto_limit = token_count(metadata.get("auto_compact_token_limit"))
        scope = metadata.get("auto_compact_token_limit_scope", "")
        if auto_limit and not comparable_context_scope(scope):
            add_detail("activity.label_boundary", f"{auto_limit:,}", colors["muted"])
        elif context_tokens is not None and auto_limit:
            remaining = int(auto_limit) - int(context_tokens)
            boundary = Text(
                f"{int(context_tokens):,} / {int(auto_limit):,} · "
                f"{float(context_tokens) / float(auto_limit):.1%}",
                style=colors["warning"] if remaining <= 0 else colors["muted"],
            )
            boundary.append(
                f" · {t('activity.remaining', language, count=f'{max(0, remaining):,}')}",
                style=colors["muted"],
            )
            add_detail("activity.label_boundary", boundary)
    plan = metadata.get("plan")
    if isinstance(plan, (list, tuple)):
        for step in plan[:8]:
            if not isinstance(step, dict):
                continue
            status = str(step.get("status") or "pending")
            marker = PLAN_MARKERS.get(status, "•")
            text = str(step.get("step") or step.get("text") or "-")
            add_detail("activity.label_step", f"{marker} {text}")
    arguments = metadata.get("arguments")
    if isinstance(arguments, str) and arguments.strip() and not _looks_serialized(arguments):
        add_detail(
            "activity.label_arg",
            _trace_excerpt(arguments, max_lines=3, max_chars=600, language=language),
        )

    exit_code = metadata.get("exit_code")
    duration = metadata.get("duration_seconds")
    footer = []
    if exit_code is not None:
        footer.append(f"exit {exit_code}")
    if isinstance(duration, (int, float)):
        footer.append(f"{float(duration):.2f}s")
    if footer:
        add_detail("activity.label_meta", " · ".join(footer))


def _timeline_line(
    event: object,
    colors: Mapping[str, str] = STATE_COLORS,
    *,
    language: str = "zh",
) -> Table:
    timestamp = _float_value(
        _value(event, "presentation_timestamp", _value(event, "timestamp", 0))
    )
    stamp = datetime.fromtimestamp(timestamp).strftime("%H:%M:%S")
    kind = str(_value(event, "kind", ""))
    severity, color = event_severity(kind, colors)
    raw_summary = readable_detail(_value(event, "summary", ""))
    summary = translate_domain_text(raw_summary, language) or t("activity.event_fallback", language)
    reconnecting = kind == "RECONNECTING" or raw_summary == "响应流正在重连"
    if kind == "UNPARSED_PAYLOAD":
        summary = t("activity.unparsed_summary", language)
    raw_detail = _value(event, "detail", "")
    failure = _value(event, "failure", None)
    failure_detail = (
        readable_detail(failure.additional_details) if isinstance(failure, FailureInfo) else ""
    )
    if reconnecting:
        detail = translate_reconnect_detail(
            reconnect_detail(raw_detail, include_message=True),
            language,
        )
        if failure_detail and failure_detail not in detail:
            detail = " · ".join(filter(None, (detail, failure_detail)))
    elif kind == "TRANSPORT_FALLBACK":
        detail = ""
    else:
        detail = translate_domain_text(readable_detail(raw_detail) or failure_detail, language)
    raw_metadata = _value(event, "metadata", {})
    metadata = cast(dict[str, object], raw_metadata) if isinstance(raw_metadata, dict) else {}
    retry_reason = readable_detail(metadata.get("retry_reason"))
    if reconnecting and retry_reason:
        detail = retry_reason
    tag = _trace_tag(kind, metadata, language)
    if kind in {"TOOL_RUNNING", "TOOL_COMPLETED"}:
        tool_label = str(
            readable_detail(metadata.get("display_name"))
            or readable_detail(metadata.get("tool_name"))
            or detail
            or t("activity.tool_fallback", language)
        )
        failed = metadata.get("exit_code") not in (None, 0) or str(
            metadata.get("completion_status") or ""
        ).lower() in {"failed", "error", "errored"}
        if kind == "TOOL_RUNNING":
            summary = t("activity.tool_running", language, tool=tool_label)
        elif failed:
            summary = t("activity.tool_failed", language, tool=tool_label)
        else:
            summary = t("activity.tool_completed", language, tool=tool_label)
        if detail == tool_label or _tool_name_is_fallback({"display_name": detail}):
            detail = ""
    table = Table.grid(expand=True, padding=0)
    table.add_column(width=8, no_wrap=True)
    table.add_column(width=3, no_wrap=True)
    table.add_column(width=9, no_wrap=True)
    table.add_column(ratio=1, overflow="fold")

    headline = Text(
        operator_text(summary, max_cells=140),
        style="bold" if severity == "INFO" else f"bold {color}",
    )
    if detail and kind != "UNPARSED_PAYLOAD":
        detail_text = operator_text(
            _trace_excerpt(detail, max_lines=2, max_chars=420, language=language),
            max_cells=220,
        )
        headline.append(f"  ·  {detail_text}", style=colors["muted"])
    table.add_row(
        Text(stamp, style=colors["muted"]),
        Text(" │ ", style=color),
        Text(tag, style=f"bold {color}" if severity != "INFO" else color),
        headline,
    )
    _add_timeline_details(table, kind, metadata, colors, language)
    return table
