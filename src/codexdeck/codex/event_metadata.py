"""Bounded tool payloads, timings and model metadata."""

from __future__ import annotations

import json
import re
from datetime import datetime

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
