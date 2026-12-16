"""Classify handoff evidence without modifying native child histories."""

import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

from websockets.exceptions import WebSocketException

from .handoff import _candidates, receipt, settle_children
from .storage import log_note

_ERRORS = (OSError, ValueError, RuntimeError, IndexError, TypeError, sqlite3.Error, WebSocketException)


@dataclass(frozen=True)
class Review:
    text: str
    reported: frozenset[tuple[str, str]]
    since: int


def review(home: Path, parent: str, since: int, channel=None, activity=None) -> Review:
    """Only this connection can establish that old open records are still live."""
    try:
        observed, delivered = activity.snapshot() if activity else (frozenset(), frozenset())
        candidates = _candidates(home, parent, since, observed=observed)
        loaded = set()
        if channel and any(item[-1] == "inProgress" for item in candidates):
            try:
                loaded = channel.loaded()
            except _ERRORS:
                log_note(home, f"子代理运行状态不可读 · 主会话={parent}")
        pinned = []
        states = {}
        turns = {}
        for item in candidates:
            tid, _, _, turn, status = item
            pair = (tid, turn)
            if pair in delivered:
                continue
            turns[tid] = turn
            if status == "failed":
                states[tid] = "额度中断"
            elif status == "completed":
                states[tid] = "已完成"
            elif status == "inProgress":
                if pair in observed:
                    states[tid] = "未确认停止"
                if tid in loaded:
                    pinned.append(item)
        if pinned:
            live = settle_children(home, parent, since, channel.request, grace=0.2,
                                   candidates=pinned, witnessed=observed)
            states.update(live)
        if activity:
            _, delivered = activity.snapshot()
            states = {tid: label for tid, label in states.items() if (tid, turns[tid]) not in delivered}
        reported = frozenset((tid, turns[tid]) for tid, label in states.items() if label == "额度中断")
        if candidates:
            counts = " ".join(f"{label}={list(states.values()).count(label)}"
                              for label in ("额度中断", "已中断", "未确认停止", "已完成"))
            log_note(home, f"子代理交接 · 主会话={parent} 候选={len(candidates)} 已加载={len(pinned)} "
                           f"静默={len(candidates) - len(states)} 提醒={len(states)} {counts}")
        return Review(receipt(states), reported, since)
    except _ERRORS as exc:
        log_note(home, f"子代理核查不可用 · 主会话={parent} {type(exc).__name__}")
        return Review("", frozenset(), since)


def review_now(home, parent, channel, activity):
    return review(home, parent, int(time.time()) - 15, channel, activity)
