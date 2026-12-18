"""Provider and account visibility checks and alignment."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import tomllib
from pathlib import Path
from typing import Any

from .sessions_catalog import indexed_rollout, session_files
from .sessions_metadata import build_patched_session_meta_line, patch_rollout_line1_inplace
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


def cmd_align(args: argparse.Namespace, *, catalog=None) -> int:
    target_provider, provider_source = detect_target_provider(args.codex_home, args.provider)
    current_acct = detect_current_account_id(args.codex_home)
    clear_account = not args.keep_account
    check_index = not args.no_index

    scan = scan_visibility_alignment(
        args.codex_home,
        target_provider,
        active_only=args.active_only,
        clear_account=clear_account,
        check_index=check_index,
        catalog=catalog,
    )
    state_db: Path = scan["state_db"]
    db_prov = scan["db_provider_fixes"]
    db_acct = scan["db_account_fixes"]
    roll_fixes = scan["rollout_fixes"]
    roll_errs = scan["rollout_errors"]
    idx_issues = scan["index_issues"]

    total_fixes = len(db_prov) + len(db_acct) + len(roll_fixes) + int(idx_issues["bad_lines"])

    if not args.execute:
        if args.json:
            print(
                json.dumps(
                    {
                        "mode": "dry-run",
                        "action": "align",
                        "codex_home": str(args.codex_home),
                        "state_db": str(state_db),
                        "target_provider": target_provider,
                        "provider_source": provider_source,
                        "current_account_id": current_acct,
                        "active_only": args.active_only,
                        "clear_account": clear_account,
                        "check_index": check_index,
                        "total_scanned": scan["total_scanned"],
                        "total_pending_fixes": total_fixes,
                        "db_provider_fixes": db_prov,
                        "db_account_fixes": db_acct,
                        "rollout_fixes": roll_fixes,
                        "rollout_errors": roll_errs,
                        "index_issues": idx_issues,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 1 if roll_errs else 0

        prov_a, prov_ar = _split_active_archived(db_prov)
        acct_a, acct_ar = _split_active_archived(db_acct)
        roll_a, roll_ar = _split_active_archived(roll_fixes)

        print("模式：预览（零修改）  |  指令：align（会话可见性对齐）")
        print(f"Codex 目录：{args.codex_home}  (DB: {state_db.name}, 扫描 {scan['total_scanned']} 条)")
        print(f"目标 model_provider：{target_provider}（来源：{provider_source}）")
        print(f"当前登录 account_id：{current_acct or '未检测到'}")
        print(f"处理范围：{'仅活跃会话' if args.active_only else '活跃 + 归档会话'}  |  旧账号解绑：{'启用' if clear_account else '跳过(--keep-account)'}")
        print("─" * 76)
        print(f"  DB model_provider 需对齐      : {len(db_prov):>4} 条（活跃 {prov_a} / 归档 {prov_ar}）")
        print(f"  DB 旧账号绑定需清除           : {len(db_acct):>4} 条（活跃 {acct_a} / 归档 {acct_ar}）")
        print(f"  Rollout 第 1 行账号绑定需清除 : {len(roll_fixes):>4} 个（活跃 {roll_a} / 归档 {roll_ar}，原地等长无损）")
        if check_index:
            print(
                f"  session_index.jsonl 异常行    : {idx_issues['bad_lines']:>4} 行"
                f"（NUL={idx_issues['nul_lines']} / 空行={idx_issues['blank_lines']} / 坏JSON={idx_issues['invalid_json_lines']}）"
            )

        if roll_errs:
            print(f"\n警告：有 {len(roll_errs)} 个 rollout 第 1 行检查失败：", file=sys.stderr)
            for err in roll_errs[:10]:
                print(f"  - {err['id'][:12]} ({err['label']}): {err['error']}", file=sys.stderr)

        combined: dict[str, dict[str, Any]] = {}
        for item in db_prov:
            combined.setdefault(item["id"], {**item, "reasons": []})["reasons"].append(
                f"provider:{item['model_provider'] or '-'}→{target_provider}"
            )
        for item in db_acct:
            combined.setdefault(item["id"], {**item, "reasons": []})["reasons"].append("db_account")
        for item in roll_fixes:
            combined.setdefault(item["id"], {**item, "reasons": []})["reasons"].append("rollout_meta")

        if combined:
            sample = list(combined.values())[:15]
            print(f"\n待对齐会话样本（显示 {len(sample)} / {len(combined)} 条）：")
            for item in sample:
                tag = "归档" if item["archived"] else (item["thread_source"] or "active")
                print(
                    f"  • [{tag:<12}] {item['id'][:12]}  {item['label']:<18}  "
                    f"{', '.join(item['reasons'])}  {item['cwd'] or '-'}"
                )

        if total_fixes == 0 and not roll_errs:
            print("\n所有会话可见性已对齐，无需修复。")
        else:
            extra_flags: list[str] = []
            if args.provider:
                extra_flags.append(f"--provider {target_provider}")
            if args.active_only:
                extra_flags.append("--active-only")
            if args.keep_account:
                extra_flags.append("--keep-account")
            if args.no_index:
                extra_flags.append("--no-index")
            flag_str = (" " + " ".join(extra_flags)) if extra_flags else ""
            print(f"\n仅预览；确认无误后执行：codex-sessions align -e{flag_str}")
        return 1 if roll_errs else 0

    if total_fixes == 0 and not roll_errs:
        if args.json:
            print(
                json.dumps(
                    {
                        "mode": "execute",
                        "action": "align",
                        "codex_home": str(args.codex_home),
                        "target_provider": target_provider,
                        "db_provider_updated": 0,
                        "db_account_cleared": 0,
                        "rollouts_patched": 0,
                        "rollout_failed": [],
                        "index_removed_lines": 0,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            print("所有会话可见性已对齐，无需修复。")
        return 0

    return _apply_alignment(args, scan, target_provider, provider_source)


def _apply_alignment(args, scan, target_provider: str, provider_source: str) -> int:
    state_db = scan["state_db"]
    clear_account = not args.keep_account
    check_index = not args.no_index
    db_prov = scan["db_provider_fixes"]
    db_acct = scan["db_account_fixes"]
    roll_fixes = scan["rollout_fixes"]
    roll_errs = scan["rollout_errors"]
    idx_issues = scan["index_issues"]
    # Execute Phase 1: SQLite updates in a single transaction
    db_provider_updated = 0
    db_account_cleared = 0
    if db_prov or db_acct:
        conn = sqlite3.connect(str(state_db), timeout=15.0)
        try:
            conn.execute("PRAGMA busy_timeout = 15000")
            active_clause = " AND COALESCE(archived, 0) = 0" if args.active_only else ""
            with conn:
                if db_prov:
                    cur = conn.execute(
                        f"UPDATE threads SET model_provider = ? "
                        f"WHERE COALESCE(model_provider, '') != ?{active_clause}",
                        (target_provider, target_provider),
                    )
                    db_provider_updated = max(0, cur.rowcount)
                if clear_account and db_acct:
                    set_parts: list[str] = []
                    where_parts: list[str] = []
                    if scan["has_creator_account"]:
                        set_parts.append("creator_account_id = NULL")
                        where_parts.append("creator_account_id IS NOT NULL")
                    if scan["has_creator_user"]:
                        set_parts.append("creator_user_id = NULL")
                        where_parts.append("creator_user_id IS NOT NULL")
                    if set_parts:
                        cur = conn.execute(
                            f"UPDATE threads SET {', '.join(set_parts)} "
                            f"WHERE ({' OR '.join(where_parts)}){active_clause}"
                        )
                        db_account_cleared = max(0, cur.rowcount)
            qc = conn.execute("PRAGMA quick_check(1)").fetchone()
            if qc is None or qc[0] != "ok":
                raise RuntimeError(f"SQLite PRAGMA quick_check 异常：{qc}")
        finally:
            conn.close()

    # Execute Phase 2: Lossless byte-exact in-place patch of rollout line 1
    rollouts_patched = 0
    rollout_failed: list[dict[str, str]] = list(
        {"id": e["id"], "rollout_path": e["rollout_path"], "error": e["error"]}
        for e in roll_errs
    )
    for item in roll_fixes:
        rpath = Path(item["rollout_path"])
        try:
            res = patch_rollout_line1_inplace(rpath)
            if res.get("changed"):
                rollouts_patched += 1
        except Exception as exc:
            rollout_failed.append(
                {"id": item["id"], "rollout_path": str(rpath), "error": str(exc)}
            )

    # Execute Phase 3: Clean session_index.jsonl
    index_removed = 0
    if check_index and idx_issues["bad_lines"] > 0:
        index_removed = clean_session_index(args.codex_home)["removed"]

    if args.json:
        print(
            json.dumps(
                {
                    "mode": "execute",
                    "action": "align",
                    "codex_home": str(args.codex_home),
                    "target_provider": target_provider,
                    "provider_source": provider_source,
                    "db_provider_updated": db_provider_updated,
                    "db_account_cleared": db_account_cleared,
                    "rollouts_patched": rollouts_patched,
                    "rollout_failed": rollout_failed,
                    "index_removed_lines": index_removed,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 1 if rollout_failed else 0

    print(f"模式：执行  |  指令：align（目标 provider={target_provider}）")
    print(f"  ✓ DB model_provider 对齐   : {db_provider_updated} 条")
    print(f"  ✓ DB 旧账号绑定清除        : {db_account_cleared} 条")
    print(f"  ✓ Rollout 第 1 行无损修复  : {rollouts_patched} 个")
    print(f"  ✓ session_index 异常行清理 : {index_removed} 行")
    if rollout_failed:
        print(f"\n失败 {len(rollout_failed)} 个 rollout 文件：", file=sys.stderr)
        for item in rollout_failed[:10]:
            print(f"  - {item['id'][:12]} ({item['rollout_path']}): {item['error']}", file=sys.stderr)
        return 1
    print("\n说明：修复已立即生效；在其他工作目录运行 `codex resume --all` 可查看跨目录的全部主会话。")
    return 0
