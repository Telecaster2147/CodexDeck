"""Provider and account visibility checks and alignment."""

from __future__ import annotations

import json
import os
import tomllib
from pathlib import Path
from typing import Any


def detect_target_provider(codex_home: Path, explicit: str | None = None) -> tuple[str, str]:
    """Resolve target model_provider from --provider, config.toml, or default 'openai'."""
    if explicit is not None and explicit.strip():
        return explicit.strip(), "--provider"
    cfg_path = codex_home / "config.toml"
    if cfg_path.is_file():
        try:
            data = tomllib.loads(cfg_path.read_text(encoding="utf-8", errors="replace"))
            prov = data.get("model_provider")
            if isinstance(prov, str) and prov.strip():
                return prov.strip(), "config.toml"
        except (OSError, tomllib.TOMLDecodeError):
            pass
    return "openai", "default"


def detect_current_account_id(codex_home: Path) -> str | None:
    """Best-effort read-only lookup of current ChatGPT account_id from auth.json (no secrets returned)."""
    auth_path = codex_home / "auth.json"
    if not auth_path.is_file():
        return None
    try:
        data = json.loads(auth_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    tokens = data.get("tokens")
    if isinstance(tokens, dict):
        acct = tokens.get("account_id")
        if isinstance(acct, str) and acct.strip():
            return acct.strip()
    acct = data.get("account_id")
    if isinstance(acct, str) and acct.strip():
        return acct.strip()
    return None


def scan_session_index_issues(codex_home: Path) -> dict[str, Any]:
    """Inspect session_index.jsonl for NUL-corrupted, blank, or invalid JSON lines."""
    idx_path = codex_home / "session_index.jsonl"
    if not idx_path.is_file():
        return {
            "exists": False,
            "path": str(idx_path),
            "total_lines": 0,
            "valid_lines": 0,
            "nul_lines": 0,
            "blank_lines": 0,
            "invalid_json_lines": 0,
            "bad_lines": 0,
        }
    raw = idx_path.read_bytes()
    lines = raw.splitlines(keepends=True)
    nul_lines = 0
    blank_lines = 0
    invalid_lines = 0
    valid_lines = 0
    for item in lines:
        if b"\x00" in item:
            nul_lines += 1
            continue
        stripped = item.strip()
        if not stripped:
            blank_lines += 1
            continue
        try:
            obj = json.loads(stripped.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            invalid_lines += 1
            continue
        if not isinstance(obj, dict):
            invalid_lines += 1
            continue
        valid_lines += 1
    bad_lines = nul_lines + blank_lines + invalid_lines
    return {
        "exists": True,
        "path": str(idx_path),
        "total_lines": len(lines),
        "valid_lines": valid_lines,
        "nul_lines": nul_lines,
        "blank_lines": blank_lines,
        "invalid_json_lines": invalid_lines,
        "bad_lines": bad_lines,
    }


def clean_session_index(codex_home: Path) -> dict[str, int]:
    """Atomically remove NUL-corrupted, blank, and invalid JSON lines from session_index.jsonl."""
    idx_path = codex_home / "session_index.jsonl"
    if not idx_path.is_file():
        return {"removed": 0, "kept": 0}
    raw = idx_path.read_bytes()
    kept: list[bytes] = []
    removed = 0
    for item in raw.splitlines(keepends=True):
        if b"\x00" in item or not item.strip():
            removed += 1
            continue
        try:
            obj = json.loads(item.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            removed += 1
            continue
        if not isinstance(obj, dict):
            removed += 1
            continue
        if not item.endswith(b"\n"):
            item += b"\n"
        kept.append(item)
    if removed:
        tmp = idx_path.with_suffix(".jsonl.tmp")
        tmp.write_bytes(b"".join(kept))
        os.replace(tmp, idx_path)
    return {"removed": removed, "kept": len(kept)}
