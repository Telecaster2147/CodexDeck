"""Format pagination and deletion recovery details returned by maintenance."""

from ..sessions import fmt_size

HISTORY_TOOLS = ("history-stats", "prune-history", "restore-history")
RECOVERY_TOOL = "recover"

LABELS = {
    "zh": {
        "history": "分页记录",
        "images": "内嵌图片记录",
        "free": "空闲页",
        "copies": "副本",
        "keep": "保留",
        "committed": "已提交",
        "skipped": "跳过",
        "saved": "磁盘净回收",
        "unknown": "未知",
        "prune_hint": "只清理已验证的分页副本。保留共享正文与完整来源，恢复前直接读取分页可能为空。",
        "no_recovery": "当前范围内无待收尾记录。",
        "journal": "删除记录所在 Home",
        "metadata": "索引所在 Home",
        "retained": "保留",
    },
    "en": {
        "history": "Pagination records",
        "images": "Embedded image records",
        "free": "Free pages",
        "copies": "Copies",
        "keep": "Keep",
        "committed": "Committed",
        "skipped": "Skipped",
        "saved": "Net disk space recovered",
        "unknown": "Unknown",
        "prune_hint": "Only verified pagination copies are removed. Shared session files and a complete "
        "source are retained. Direct pagination reads may be empty until restored.",
        "no_recovery": "No interrupted deletion records in this scope.",
        "journal": "Deletion journal Home",
        "metadata": "Index Homes",
        "retained": "Retained",
    },
}


def history_lines(operation: str, data: dict, lang: str) -> list[str]:
    labels = LABELS[lang]

    def size(key: str, value: int | None) -> str:
        formatted = labels["unknown"]
        if value is not None:
            formatted = f"-{fmt_size(-value)}" if value < 0 else fmt_size(value)
        return f"{labels[key]} {formatted}"

    def records(row: dict, field: str) -> str:
        return f"{size('history', row[field])} · {size('images', row.get('image_bytes', 0))}"

    if operation == "history-stats":
        return [
            records(data, "item_bytes"),
            *(
                f"{row['home']} / {row['db']} · {fmt_size(row['bytes'])} · "
                f"{size('free', row['free_bytes'])} · {records(row, 'item_bytes')}"
                for row in data["homes"]
            ),
            *(
                f"{row['thread']} · {labels['copies']} {row['copies']} · {records(row, 'bytes')}"
                for row in data["threads"]
            ),
        ]
    if operation == "restore-history":
        return [
            f"{data['source']} → {data['home']} · {data['thread']} · "
            f"{size('history', data['bytes'])}",
        ]

    lines = [labels["prune_hint"], size("history", data["item_bytes"])]
    for row in data["targets"]:
        message = (f"{row['home']} · {row['thread']} · {records(row, 'bytes')} · "
                   f"{labels['keep']} {row['keep']}")
        detail = row.get("error") or row.get("warning")
        if row.get("committed"):
            message += f" · {labels['committed']}"
        lines.append(f"{message} · {detail}" if detail else message)
    for row in data.get("skipped", []):
        lines.append(f"{labels['skipped']} {row['home']} · {row['thread']} · {row['reason']}")
    if data.get("execute"):
        compactions = data.get("compactions", [])
        total = data.get("saved_bytes") if all(row.get("saved_bytes") is not None for row in compactions) else None
        lines.append(size("saved", total))
        for row in compactions:
            message = f"{row['home']} / {row['db']} · {size('saved', row.get('saved_bytes'))}"
            lines.append(f"{message} · {row['warning']}" if row.get("warning") else message)
    return lines


def recovery_lines(data: dict, lang: str) -> list[str]:
    labels = LABELS[lang]
    lines = []
    for row in data.get("targets", []):
        lines.append(f"{labels['journal']} {row['journal_home']}")
        if row["homes"]:
            lines.append(f"{labels['metadata']} {', '.join(row['homes'])}")
        lines.extend(f"  {tid}" for tid in row["ids"])
    for home, reasons in data.get("skipped_shared", {}).items():
        lines.extend(f"{labels['retained']} {home} · {tid} · {reason}" for tid, reason in reasons.items())
    return lines or [labels["no_recovery"]]
