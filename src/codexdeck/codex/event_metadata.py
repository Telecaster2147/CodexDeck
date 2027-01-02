"""Bounded tool payloads, timings and model metadata."""

from __future__ import annotations

import json
import re
import shlex
from datetime import datetime
from typing import Any

from codexdeck.utils import redact_sensitive

TOOL_OUTPUT_TYPES = {
    "custom_tool_call_output",
    "function_call_output",
    "local_shell_call_output",
    "tool_search_output",
    "exec_command_end",
    "mcp_tool_call_end",
    "dynamic_tool_call_end",
}


TOOL_LABELS = {
    "exec": "Shell 命令",
    "exec_command": "Shell 命令",
    "local_shell_call": "Shell 命令",
    "apply_patch": "应用补丁",
    "patch_apply": "应用补丁",
    "write_file": "写入文件",
    "read_file": "读取文件",
    "update_plan": "更新计划",
    "wait": "等待后台任务",
    "write_stdin": "后台任务交互",
    "web_search": "网页搜索",
    "search_query": "网页搜索",
    "tool_search_call": "发现工具",
    "image_generation": "生成图片",
    "clock.sleep": "等待",
}


def parse_timestamp(value: object) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return 0.0


def _number(value: object) -> int | float | None:
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _structured_text(value: object) -> str:
    """Extract human-readable text from current reasoning/message protocol shapes."""

    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(filter(None, (_structured_text(item) for item in value)))
    if isinstance(value, dict):
        for key in ("text", "summary_text", "content", "message"):
            text = _structured_text(value.get(key))
            if text:
                return text
    return ""


def _bounded_metadata_text(value: object, limit: int = 1600) -> str:
    if value in (None, ""):
        return ""
    if isinstance(value, str):
        text = value
    else:
        try:
            text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        except (TypeError, ValueError):
            text = str(value)
    text = redact_sensitive(text).strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _patch_files(value: object) -> list[str]:
    text = _bounded_metadata_text(value, 128 * 1024)
    text = text.replace("\\r\\n", "\n").replace("\\n", "\n")
    files = re.findall(
        r"(?m)^\*\*\* (?:Add|Update|Delete|Move) File:\s*(.+?)\s*$",
        text,
    )
    return list(dict.fromkeys(item.strip() for item in files if item.strip()))


def _nested_exec_input(value: object) -> tuple[str, str]:
    if not isinstance(value, str):
        return "", ""
    commands: list[str] = []
    workdirs: list[str] = []
    for match in re.finditer(r"tools\.exec_command\(\s*", value):
        try:
            arguments, _ = json.JSONDecoder().raw_decode(value[match.end() :])
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(arguments, dict):
            continue
        command = _bounded_metadata_text(arguments.get("cmd"), 1200)
        workdir = _bounded_metadata_text(arguments.get("workdir"), 320)
        if command:
            commands.append(command)
        if workdir:
            workdirs.append(workdir)
        if len(commands) >= 6:
            break
    unique_workdirs = list(dict.fromkeys(workdirs))
    return (
        "\n".join(commands),
        unique_workdirs[0] if len(unique_workdirs) == 1 else "",
    )


def _nested_tool_names(value: object) -> list[str]:
    if not isinstance(value, str):
        return []
    return list(dict.fromkeys(re.findall(r"\btools\.([a-zA-Z_][a-zA-Z0-9_]*)\s*\(", value)))


def _timing(payload: dict[str, Any]) -> dict[str, Any]:
    metadata: dict[str, Any] = {}
    for source, target in (
        ("started_at", "started_at"),
        ("completed_at", "completed_at"),
        ("start_time", "started_at"),
        ("end_time", "completed_at"),
    ):
        if source in payload:
            metadata[target] = parse_timestamp(payload[source])
    for source, target in (
        ("started_at_ms", "started_at"),
        ("completed_at_ms", "completed_at"),
    ):
        value = _number(payload.get(source))
        if value is not None:
            metadata[target] = float(value) / 1000.0
    duration = _number(payload.get("duration_ms"))
    if duration is not None:
        metadata["duration_seconds"] = float(duration) / 1000.0
    direct_duration = _number(payload.get("duration"))
    if direct_duration is not None:
        metadata["duration_seconds"] = float(direct_duration)
    ttft = _number(payload.get("time_to_first_token_ms"))
    if ttft is not None:
        metadata["time_to_first_token_seconds"] = float(ttft) / 1000.0
    return metadata


def _background_tool_output(value: object) -> tuple[str, dict[str, Any]]:
    output = _bounded_metadata_text(value)
    match = re.fullmatch(
        r"Script running with cell ID (?P<cell_id>\S+)\s*\n"
        r"Wall time (?P<waited>\d+(?:\.\d+)?) seconds\s*\n"
        r"Output:\s*(?P<output>.*)",
        output,
        flags=re.DOTALL,
    )
    if not match:
        return output, {}
    actual_output = match.group("output").strip()
    return actual_output, {
        "background_running": True,
        "background_cell_id": match.group("cell_id"),
        "background_wait_seconds": float(match.group("waited")),
        "background_output_empty": not actual_output,
    }


def comparable_context_scope(value: object) -> bool:
    """Only legacy and total limits can be compared without the prefix length."""
    return value in ("", "total")


def token_count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _token_metadata(payload: dict[str, Any]) -> dict[str, Any]:
    info = payload.get("info")
    info = info if isinstance(info, dict) else payload
    total = info.get("total_token_usage") or info.get("total_usage") or {}
    last = info.get("last_token_usage") or info.get("last_usage") or {}
    total = total if isinstance(total, dict) else {}
    last = last if isinstance(last, dict) else {}
    context_window = info.get("model_context_window", info.get("context_window"))
    context_tokens = info.get("context_tokens", last.get("input_tokens"))
    metadata = {
        "total_usage": total,
        "last_usage": last,
        "context_window": token_count(context_window),
        "context_tokens": token_count(context_tokens),
    }
    rate_limits = payload.get("rate_limits") or info.get("rate_limits")
    if isinstance(rate_limits, dict):
        metadata["rate_limits"] = rate_limits
    return metadata


def _tool_metadata(payload: dict[str, Any], item_type: str) -> dict[str, Any]:
    item = payload.get("item")
    item = item if isinstance(item, dict) else {}
    input_value = (
        payload.get("input")
        or payload.get("arguments")
        or item.get("input")
        or item.get("arguments")
    )
    output_value = (
        payload.get("output")
        or payload.get("result")
        or item.get("output")
        or item.get("result")
        or payload.get("aggregated_output")
        or item.get("aggregated_output")
    )
    command_value = payload.get("command") or item.get("command")
    command = (
        shlex.join(str(part) for part in command_value)
        if isinstance(command_value, list)
        else _bounded_metadata_text(command_value, 1200)
    )
    cwd = _bounded_metadata_text(payload.get("cwd") or item.get("cwd"), 320)
    nested_command, nested_cwd = _nested_exec_input(input_value)
    command = command or nested_command
    cwd = cwd or nested_cwd
    files = _patch_files(input_value)
    output, background = _background_tool_output(output_value)
    metadata = {**_timing(payload), **background}
    call_id = payload.get("call_id") or payload.get("id") or item.get("id") or item.get("call_id")
    nested_tools = _nested_tool_names(input_value)
    server = _bounded_metadata_text(payload.get("server") or item.get("server"), 160)
    explicit_name = str(
        payload.get("name") or item.get("name") or payload.get("tool") or item.get("tool") or ""
    ).strip()
    fallback_name = not explicit_name
    tool_names: list[str] = []
    if explicit_name.lower() == "exec" and nested_tools:
        tool_names = nested_tools
    elif explicit_name:
        tool_names = [explicit_name]
    elif nested_tools:
        tool_names = nested_tools
    elif command:
        tool_names = ["exec_command"]
    elif files:
        tool_names = ["apply_patch"]
    elif item_type not in TOOL_OUTPUT_TYPES:
        tool_names = [re.sub(r"_(?:begin|end|output)$", "", item_type).strip("_")]
    tool_names = list(dict.fromkeys(name for name in tool_names if name))
    tool_name = " + ".join(tool_names)
    display_parts = [TOOL_LABELS.get(name.lower(), name) for name in tool_names]
    display_name = " + ".join(display_parts)
    if server and tool_name and "mcp" in item_type.lower():
        display_name = f"MCP {server}/{tool_name}"
    normalized_names = {name.lower() for name in tool_names}
    explicit_category = str(payload.get("tool_type") or item.get("type") or "")
    if server or "mcp" in item_type.lower():
        category = "mcp"
    elif command or normalized_names & {"exec", "exec_command", "local_shell_call"}:
        category = "shell"
    elif files or normalized_names & {"apply_patch", "patch_apply", "write_file"}:
        category = "write"
    elif "update_plan" in normalized_names:
        category = "plan"
    elif any("web" in name or "search" in name for name in normalized_names):
        category = "web"
    elif any("image" in name for name in normalized_names):
        category = "image"
    elif normalized_names & {"wait", "write_stdin"}:
        category = "background"
    else:
        category = explicit_category or "tool"
    metadata.update(
        {
            "call_id": str(call_id or ""),
            "category": category,
            "tool_name": tool_name,
            "display_name": display_name,
            "display_name_is_fallback": fallback_name,
            "command": command,
            "cwd": cwd,
            "arguments": _bounded_metadata_text(input_value),
            "output": output,
            "files": files,
            "nested_tools": nested_tools,
            "server": server,
            "tool": _bounded_metadata_text(payload.get("tool") or item.get("tool"), 160),
            "command_source": _bounded_metadata_text(
                payload.get("source") or item.get("source"), 160
            ),
            "parsed_command": _bounded_metadata_text(
                payload.get("parsed_cmd") or item.get("parsed_cmd"), 800
            ),
        }
    )
    if isinstance(item.get("duration"), (int, float)):
        metadata["duration_seconds"] = float(item["duration"])
    exit_code = _number(payload.get("exit_code"))
    if exit_code is not None:
        metadata["exit_code"] = int(exit_code)
    status = payload.get("status") or payload.get("completion_status")
    if status is not None:
        metadata["completion_status"] = str(status)
    return metadata


def _collab_metadata(payload: dict[str, Any]) -> dict[str, Any]:
    status = payload.get("status")
    status = status.get("status") if isinstance(status, dict) else status
    receivers = payload.get("receiver_thread_ids") or payload.get("new_thread_ids") or []
    if not isinstance(receivers, list):
        receivers = [receivers]
    receiver = (
        payload.get("receiver_thread_id")
        or payload.get("new_thread_id")
        or payload.get("agent_thread_id")
    )
    if receiver:
        receivers.append(receiver)
    error = payload.get("error")
    if isinstance(error, dict):
        error = (
            error.get("message")
            or error.get("detail")
            or json.dumps(error, ensure_ascii=False, separators=(",", ":"))
        )
    return {
        "sender_thread_id": str(payload.get("sender_thread_id") or ""),
        "receiver_thread_ids": [str(item) for item in receivers if item],
        "agent_path": str(payload.get("agent_path") or ""),
        "nickname": str(payload.get("agent_nickname") or payload.get("nickname") or ""),
        "role": str(payload.get("agent_role") or payload.get("role") or ""),
        "model": str(payload.get("model") or ""),
        "reasoning_effort": str(payload.get("reasoning_effort") or ""),
        "status": str(status or ""),
        "error": redact_sensitive(str(error or "")),
        **_timing(payload),
    }


def _model_metadata(payload: dict[str, Any]) -> dict[str, Any]:
    collaboration = payload.get("collaboration_mode")
    collaboration = collaboration if isinstance(collaboration, dict) else {}
    settings = collaboration.get("settings")
    settings = settings if isinstance(settings, dict) else {}
    return {
        "model": str(payload.get("model") or settings.get("model") or ""),
        "reasoning_effort": str(
            payload.get("reasoning_effort") or payload.get("effort")
            or settings.get("reasoning_effort") or ""
        ),
    }
