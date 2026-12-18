"""Bounded tool payloads, timings and model metadata."""

from __future__ import annotations

import json
import re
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


def _token_metadata(payload: dict[str, Any]) -> dict[str, Any]:
    info = payload.get("info")
    info = info if isinstance(info, dict) else payload
    total = info.get("total_token_usage") or info.get("total_usage") or {}
    last = info.get("last_token_usage") or info.get("last_usage") or {}
    total = total if isinstance(total, dict) else {}
    last = last if isinstance(last, dict) else {}
    context_window = info.get("model_context_window") or info.get("context_window")
    context_tokens = info.get("context_tokens") or last.get("input_tokens")
    metadata = {
        "total_usage": total,
        "last_usage": last,
        "context_window": context_window,
        "context_tokens": context_tokens,
    }
    rate_limits = payload.get("rate_limits") or info.get("rate_limits")
    if isinstance(rate_limits, dict):
        metadata["rate_limits"] = rate_limits
    return metadata
