"""Preview and apply metadata-only recovery of interrupted deletions."""

from __future__ import annotations

import json
import stat
from collections import defaultdict
from contextlib import ExitStack

from . import sessions_delete_journal as journal_io
from .sessions_guards import digest


def scope(args):
    from . import sessions

    base = [args.codex_home]
    if args.recover_all:
        base.extend(sessions.managed_session_homes())
    return list(dict.fromkeys(peer for home in base for peer in sessions.related_homes(home)))


def command(args):
    from . import sessions

    homes = scope(args)
    targets, plans, skipped_all = [], [], defaultdict(dict)
    for owner in journal_io.pending_homes(homes):
        journal = owner / journal_io.JOURNAL
        info = journal.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"删除收尾记录不是本地文件：{journal}")
        data = json.loads(journal.read_bytes())
        scoped = sessions.related_homes(owner)
        skipped, tasks = journal_io.plan(journal, scoped, data)
        targets.append({"journal_home": str(owner), "homes": sorted(map(str, tasks)),
                        "ids": sorted({tid for ids in tasks.values() for tid in ids}),
                        "signature": digest([data, skipped])})
        plans.append((journal, scoped, data, skipped, tasks))
        if skipped:
            skipped_all[str(owner)].update(skipped)
    count = sum(len(row["ids"]) for row in targets)
    if args.execute and getattr(args, "approved_recovery", targets) != targets:
        raise RuntimeError("删除收尾范围已变化，请重新预览。")
    if args.execute and plans:
        affected = list(dict.fromkeys(home for _, scoped, _, _, _ in plans for home in scoped))
        sessions.require_idle_homes(affected)
        with ExitStack() as locks:
            for home, tid in sorted({(home, tid) for _, _, _, _, tasks in plans
                                     for home, ids in tasks.items() for tid in ids}):
                locks.enter_context(sessions.lock_thread_writer(home, tid))
            sessions.require_idle_homes(affected)
            for journal, scoped, data, skipped, tasks in plans:
                if (scoped != sessions.related_homes(journal.parent) or data != json.loads(journal.read_bytes())
                        or (skipped, tasks) != journal_io.plan(journal, scoped, data)):
                    raise RuntimeError("删除收尾范围已变化，请重新预览。")
            for journal, _, data, skipped, tasks in plans:
                journal_io.finish(journal, data, skipped, tasks)
    result = {"mode": "execute" if args.execute else "dry-run", "action": "recover-deletions",
              "codex_home": str(args.codex_home), "target_count": count, "deleted": count if args.execute else 0,
              "affected_homes": [str(home) for home in homes], "targets": targets, "skipped_shared": skipped_all}
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        for item in targets:
            print(f"{item['journal_home']} · {len(item['ids'])} 条会话待收尾")
        for owner, reasons in skipped_all.items():
            for tid, reason in reasons.items():
                print(f"{owner} · {tid} · {reason}")
        summary = f"已收尾 {count} 条会话" if args.execute else f"待收尾 {count} 条会话，加 -e 确认"
        print(summary)
    return 0
