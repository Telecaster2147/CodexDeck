"""Bilingual projections of a single storage scan."""

from codexdeck.utils import operator_text, redact_sensitive
from rich.text import Text

from ..session.store import fmt_size

CATEGORIES = {
    "state": ("状态与索引", "State & indexes"),
    "logs": ("日志", "Logs"),
    "history": ("历史", "History"),
    "plugin_tree": ("插件工作树", "Plugin worktrees"),
    "plugins": ("插件", "Plugins"),
    "installs": ("安装文件", "Install files"),
    "images": ("图片", "Images"),
    "sessions": ("会话正文", "Sessions"),
    "archives": ("归档会话", "Archives"),
    "other": ("其他", "Other"),
}

MESSAGES = {
    "idle": ("按 r 只读分析全部受管 Home", "Press r to scan all managed Homes read-only"),
    "scan": ("正在分析存储 · Ctrl+K 取消", "Scanning storage · Ctrl+K to stop"),
    "cancel": ("分析已取消", "Scan cancelled"),
    "failed": ("分析失败，请重试", "Scan failed. Try again."),
    "write": ("正在压缩单个日志库", "Compacting one log database"),
    "busy": ("任务忙，请稍后重试", "Busy. Try again later."),
    "empty": ("未发现日志库", "No log databases found"),
    "ready": ("Tab 到日志库 · ↑↓ 选择 · Enter 预览压缩",
              "Tab to logs · ↑↓ select · Enter to review"),
    "done": ("已压缩 · 净回收", "Compacted · Net savings"),
    "blocked": ("未完成，请重新分析", "Incomplete. Scan again."),
}


def size(value: int | None) -> str:
    if value is None:
        return "—"
    return ("−" if value < 0 else "") + fmt_size(abs(value))


def overview(data: dict, en: bool) -> Text:
    total = data["bytes"]
    count, warnings = data["homes"], data["warnings"]
    heading = f"{count} Homes · {size(total)}" if en else f"{count} 个 Home · {size(total)}"
    out = Text(heading, style="bold")
    if warnings:
        out.append(f" · Skipped {warnings}" if en else f" · {warnings} 项跳过", "reverse")
    return out


def breakdown(data: dict, en: bool) -> Text:
    out = Text()
    for key, value in sorted(data["categories"].items(), key=lambda pair: -pair[1]):
        label = Text(CATEGORIES.get(key, CATEGORIES["other"])[en])
        label.align("left", 17)
        blocks = round(10 * value / max(1, data["bytes"]))
        out.append_text(label)
        out.append("━" * blocks + "·" * (10 - blocks), "bold")
        out.append(f"{size(value):>12}\n")
    out.append("Estimates" if en else "候选估算", "bold")
    if "eligible_logs" in data:
        count = data["eligible_logs"]
        title = f"Eligible logs ({count})" if en else f"可压缩日志库（{count} 个）"
        out.append(f"\n{title}  {size(data['log_estimate'])}")
    for key, zh, english in (
        ("dedup", "安装去重", "Install deduplication"),
        ("history", "冷历史记录", "Cold history records"),
    ):
        out.append(f"\n{english if en else zh}  {size(data[key])}")
    out.append("\n— Unknown · Estimates vary" if en else "\n— 无法确认 · 估算与净回收可能不同", "dim")
    return out


def home(name: str) -> str:
    return operator_text(redact_sensitive(name), max_cells=512)


def prompt(row: dict, en: bool) -> Text:
    name = home(row["home"])
    actual, estimate = size(row["bytes"]), size(row["estimated_reclaim"])
    if en:
        return Text(
            f"Home · {name}\nLog database · {actual}\nEstimated free pages · {estimate}\n"
            "Rewrite this log database only. Log records are retained. Keep this Home idle. "
            "The actual space reclaimed may differ."
        )
    return Text(
        f"Home · {name}\n日志库 · {actual}\n空闲页估算 · {estimate}\n"
        "仅重写此日志库，保留日志记录。压缩期间请保持此 Home 空闲。净回收空间可能与估算不同。"
    )
