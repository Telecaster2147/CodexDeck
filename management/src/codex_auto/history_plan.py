"""Plan cold history eviction only when independent evidence covers every item."""

from __future__ import annotations

import hashlib
import time
from collections import Counter, defaultdict
from contextlib import closing
from uuid import UUID

from .history_space import MIB, is_primary_home, json_object, shared_file, signature, verify_prefix


def image_evidence(source, donor):
    images = Counter()
    for item, raw in source.execute(
        "SELECT item_id, item_json FROM thread_items WHERE thread_id=? AND item_type='imageGeneration'",
        (donor.tid,),
    ):
        value = json_object(raw, "分页图片内容损坏")
        data = value.get("result")
        if not isinstance(data, str) or not data:
            raise ValueError("图片依赖外部文件或内容缺失")
        if not isinstance(item, str):
            raise ValueError("分页图片 ID 损坏")
        images[(item, hashlib.sha256(data.encode()).hexdigest())] += 1
    return images


def _check_images(source, donor, path):
    """Require every inline image, including its item identity, in the shared event stream."""
    images = image_evidence(source, donor)
    pending = images.copy()
    ordinals = set()
    with path.open("rb") as stream:
        for line in stream:
            event = json_object(line, "正文记录损坏")
            ordinal = event.get("ordinal")
            if type(ordinal) is not int or not 0 <= ordinal < donor.position[1]:
                raise ValueError("正文缺少分页序号")
            ordinals.add(ordinal)
            kind, payload = event.get("type"), event.get("payload")
            if not isinstance(kind, str) or not isinstance(payload, dict):
                raise ValueError("正文记录损坏")
            if kind == "event_msg":
                if payload.get("type") != "item_completed":
                    continue
                item = payload.get("item")
                if not isinstance(item, dict):
                    raise ValueError("正文项目损坏")
                if item.get("kind") == "image_gen.generation":
                    item_id, result = item.get("id"), item.get("result")
                    if not isinstance(item_id, str) or not isinstance(result, str):
                        raise ValueError("正文图片内容损坏")
                    key = (item_id, hashlib.sha256(result.encode()).hexdigest())
                    if pending[key]:
                        pending[key] -= 1
    if any(pending.values()) or not ordinals or len(ordinals) != donor.position[1]:
        raise ValueError("正文末尾或图片与最新数据库不一致")
    return tuple(sorted(images.items()))


def _goal_guard(api, homes, tid):
    for home in homes:
        goal = api.read_goals(home).get(tid)
        if goal and (goal[1] or goal[0][3] not in ("complete", "completed", "achieved")):
            raise ValueError("存在未完成或待续的 Goal")


def _position_rank(row):
    return (*row.position, is_primary_home(row.home), row.size, row.home.name)


def plan(api, homes, records, *, selected=None, min_mib=32, hours=24):
    groups = defaultdict(list)
    roots = {home: (home / "sessions").resolve() for home in homes}
    for row in records:
        try:
            canonical = str(UUID(row.tid))
        except (AttributeError, TypeError, ValueError):
            continue
        if row.size >= min_mib * MIB and canonical == row.tid:
            groups[(row.tid, roots[row.home])].append(row)
    plans, skipped = [], []

    def skip(row, why):
        skipped.append(dict(home=row.home.name, thread=row.tid, reason=str(why)))

    groups = {key: copies for key, copies in groups.items() if len(copies) > 1}
    if not groups:
        return plans, skipped
    catalogs = api.session_catalogs(homes)
    busy = api.scan_codex_homes(homes)
    for (tid, root), copies in groups.items():
        peers = [h for h, path in roots.items() if path == root]
        donor = max(copies, key=_position_rank)
        try:
            path = shared_file(api, donor, catalogs[donor.home])
            stamp = signature(path)
            if time.time() - path.stat().st_mtime < hours * 3600:
                raise ValueError("最近仍有活动")
            if donor.position[0] != stamp[2] or any(
                other.position[1] > donor.position[1] for other in copies
            ):
                raise ValueError("没有覆盖正文末尾的最新完整副本")
            _goal_guard(api, peers, tid)
            with closing(api.open_sqlite_ro(donor.db)) as source:
                images = _check_images(source, donor, path)
        except (OSError, ValueError) as exc:
            skip(donor, exc)
            continue
        for row in copies:
            if row == donor or is_primary_home(row.home) or (selected and row.home != selected):
                continue
            try:
                if busy[row.home]:
                    raise ValueError("目标 Home 有活动进程")
                if shared_file(api, row, catalogs[row.home]) != path:
                    raise ValueError("未共享同一正文")
                with closing(api.open_sqlite_ro(row.db)) as db, closing(api.open_sqlite_ro(donor.db)) as ref:
                    db.execute("BEGIN")
                    ref.execute("BEGIN")
                    verify_prefix(api, row, db, donor, ref, path)
                if stamp != signature(path):
                    raise ValueError("扫描期间正文发生变化")
            except (OSError, ValueError) as exc:
                skip(row, exc)
                continue
            identities = {db: signature(db)[:2] for db in (row.db, donor.db)}
            plans.append((row, donor, path, stamp, peers, identities, images))
    return plans, skipped
