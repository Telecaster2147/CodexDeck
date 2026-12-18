"""Provider and account visibility checks and alignment."""

from __future__ import annotations

import json
import os
import tomllib
from pathlib import Path
from typing import Any

from .sessions_catalog import indexed_rollout, session_files
from .sessions_metadata import build_patched_session_meta_line
from .sessions_store import _truncate, find_state_db, open_sqlite_ro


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


def scan_visibility_alignment(
    codex_home: Path,
    target_provider: str,
    *,
    active_only: bool = False,
    clear_account: bool = True,
    check_index: bool = True,
    catalog=None,
) -> dict[str, Any]:
    """Scan state_*.sqlite, rollout line-1 session_meta, and session_index.jsonl for visibility mismatches."""
    state_db = find_state_db(codex_home)
    conn = open_sqlite_ro(state_db)
    try:
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(threads)")}
        wanted = [
            "id",
            "name",
            "title",
            "cwd",
            "archived",
            "thread_source",
            "source",
            "rollout_path",
            "model_provider",
            "creator_account_id",
            "creator_user_id",
            "updated_at",
        ]
        select_exprs = [c if c in cols else f"NULL AS {c}" for c in wanted]
        where_sql = "WHERE COALESCE(archived, 0) = 0" if active_only else ""
        rows = conn.execute(
            f"SELECT {', '.join(select_exprs)} FROM threads {where_sql} ORDER BY updated_at DESC"
        ).fetchall()
    finally:
        conn.close()

    has_creator_account = "creator_account_id" in cols
    has_creator_user = "creator_user_id" in cols

    db_provider_fixes: list[dict[str, Any]] = []
    db_account_fixes: list[dict[str, Any]] = []
    rollout_fixes: list[dict[str, Any]] = []
    rollout_errors: list[dict[str, Any]] = []
    seen_rollouts: set[Path] = set()
    files = session_files(codex_home) if catalog is None else catalog

    for row in rows:
        tid = row["id"]
        archived = int(row["archived"] or 0)
        cur_prov = row["model_provider"] or ""
        cur_acct = row["creator_account_id"]
        cur_user = row["creator_user_id"]
        raw_path = row["rollout_path"] or ""
        path, _ = indexed_rollout(raw_path, files.get(tid, []))
        rpath_str = str(path) if path else ""
        label = row["name"] or _truncate((row["title"] or "").replace("\n", " "), 32) or tid[:12]
        entry_meta = {
            "id": tid,
            "name": row["name"],
            "label": label,
            "cwd": row["cwd"] or "",
            "archived": archived,
            "thread_source": row["thread_source"] or "",
            "source": row["source"] or "",
            "model_provider": cur_prov,
            "creator_account_id": cur_acct,
            "creator_user_id": cur_user,
            "rollout_path": rpath_str,
        }

        if cur_prov != target_provider:
            db_provider_fixes.append(entry_meta)
        if clear_account and (cur_acct is not None or cur_user is not None):
            db_account_fixes.append(entry_meta)

        if clear_account and rpath_str:
            rpath = Path(rpath_str)
            if rpath.is_file() and rpath not in seen_rollouts:
                seen_rollouts.add(rpath)
                try:
                    with rpath.open("rb") as fh:
                        line1 = fh.readline()
                    patched, info = build_patched_session_meta_line(line1)
                    if patched is not None:
                        rollout_fixes.append({**entry_meta, **info})
                except Exception as exc:
                    rollout_errors.append(
                        {"id": tid, "label": label, "rollout_path": rpath_str, "error": str(exc)}
                    )

    index_issues = (
        scan_session_index_issues(codex_home)
        if check_index
        else {
            "exists": (codex_home / "session_index.jsonl").is_file(),
            "path": str(codex_home / "session_index.jsonl"),
            "total_lines": 0,
            "valid_lines": 0,
            "nul_lines": 0,
            "blank_lines": 0,
            "invalid_json_lines": 0,
            "bad_lines": 0,
        }
    )

    return {
        "state_db": state_db,
        "has_creator_account": has_creator_account,
        "has_creator_user": has_creator_user,
        "total_scanned": len(rows),
        "db_provider_fixes": db_provider_fixes,
        "db_account_fixes": db_account_fixes,
        "rollout_fixes": rollout_fixes,
        "rollout_errors": rollout_errors,
        "index_issues": index_issues,
    }


def _split_active_archived(items: list[dict[str, Any]]) -> tuple[int, int]:
    active = sum(1 for item in items if not item.get("archived"))
    return active, len(items) - active
