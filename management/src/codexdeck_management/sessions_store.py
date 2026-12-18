"""Thread records, category policy and local SQLite access."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

VERSION = "1.1.0"


CATEGORY_ORDER = (
    "main",
    "subagent",
    "fork_ancestor",
    "sidechat",
    "review",
    "archived",
    "ghost",
    "empty",
    "other",
)


CATEGORY_LABELS = {
    "main": "在用主会话 (protected)",
    "subagent": "活跃 Subagent",
    "fork_ancestor": "受 Fork 链保护 (protected)",
    "sidechat": "Side Chat",
    "review": "Guardian Review",
    "archived": "已归档会话 (Archived)",
    "ghost": "缺文件幽灵会话 (Ghost)",
    "empty": "空会话",
    "other": "其他未分类 (protected)",
}


DEFAULT_PRUNE_CATEGORIES = ("review", "sidechat", "archived", "ghost")


ATOMIC_COMMANDS = {
    "prune-reviews": ("review", "Guardian Review 会话"),
    "prune-sidechats": ("sidechat", "Side Chat 会话"),
    "prune-archived": ("archived", "已归档会话"),
    "prune-ghosts": ("ghost", "缺文件幽灵会话"),
    "prune-empty": ("empty", "满 24 小时且无历史或依赖的空会话"),
}


@dataclass(frozen=True)
class ThreadRecord:
    id: str
    rollout_path: str
    created_at: int
    updated_at: int
    source: str
    cwd: str
    title: str
    tokens_used: int
    archived: int
    archived_at: int | None
    agent_nickname: str | None
    agent_role: str | None
    thread_source: str | None
    name: str | None
    is_pinned: int
    attached_thread_parent_id: str | None
    rollout_exists: bool
    rollout_size: int
    category: str
    parent_ids: tuple[str, ...]
    root_main_id: str | None
    forked_from_id: str | None
    fork_protected_by: tuple[str, ...]
    protected: bool

    def display_name(self) -> str:
        if self.name:
            return self.name
        if self.agent_nickname:
            role = f"/{self.agent_role}" if self.agent_role else ""
            return f"{self.agent_nickname}{role}"
        if self.title:
            return _truncate(self.title.replace("\n", " "), 40)
        return self.id[:12]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _truncate(text: str, limit: int) -> str:
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 1)] + "…"
