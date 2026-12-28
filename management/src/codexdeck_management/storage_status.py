"""Bilingual log eligibility messages. Never present raw error text."""

REASONS = {
    "ready": ("可压缩", "Ready"),
    "missing": ("未找到日志库", "No log DB"),
    "small": ("未达压缩阈值", "Below threshold"),
    "active": ("正在使用", "In use"),
    "unverified": ("占用不明", "Usage unknown"),
    "unsafe": ("路径或权限异常", "Unsafe path or permissions"),
    "unsupported": ("库结构不支持", "Unsupported schema"),
    "busy": ("写入或维护中", "Journal or lock busy"),
    "space": ("磁盘空间不足", "Low disk space"),
    "changed": ("已变化，重新分析", "Changed, rescan"),
    "invalid": ("校验失败", "Verification failed"),
}


def reason(code: str, en: bool = False) -> str:
    return REASONS.get(code, ("无法确认", "Unavailable"))[en]
