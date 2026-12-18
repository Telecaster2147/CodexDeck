"""Actions and additional quota details for the selected Home."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from codex_auto import cli, quota

from ..homes import home_ref, verify_home
from ..panel_common import Choice, ChoiceDialog
from ..panel_data import query_stopped, timestamp_label, translate_status
from ..tasks import Task, busy, notify_busy, submit

if TYPE_CHECKING:
    from ..panel import QuotaPage

_WAKE_LABELS = {
    "pending": "待发送",
    "sent": "已发待核",
    "confirmed": "唤醒确认",
    "skipped": "跳过唤醒",
    "failed": "唤醒失败",
}


def wake_one(page: QuotaPage) -> None:
    if busy(page, lane="quota"):
        notify_busy(page)
        return
    name = page._selected_name()
    if name is None or not page._rows[name].exists:
        return
    try:
        target = home_ref(name)
        entry = quota.load_snapshots(page.directory).get(name)
    except (OSError, ValueError):
        label = "Could not verify the selected Home" if page._en() else "无法确认选中的 Home"
        page._notice(f"{name} · {label}", severity="warn")
        return
    identity = entry.get("identity") if isinstance(entry, dict) else None

    def verify_target() -> None:
        try:
            verify_home(target)
        except (OSError, ValueError):
            raise quota.ProbeError("Home 已变化，请重新选择") from None

    def finish(status: str, reason: str | None = None) -> None:
        from ..panel import RowProgress

        page._query_running = False
        if status == "confirmed" and page._batch_confirmed is not None:
            page._batch_confirmed = page._batch_confirmed.union({name})
        page.refresh_page()
        if query_stopped(reason):
            page._display_progress(name, RowProgress("查询已停止"))
            page._notice(f"{name} · {translate_status('查询已停止', page._lang())}")
            return
        label = _WAKE_LABELS[status]
        page._display_progress(name, RowProgress(label, reason or ""))
        lang = page._lang()
        message = f"{name} · {translate_status(label, lang)}"
        if reason:
            message += f" · {translate_status(reason, lang)}"
        severity = {"confirmed": "ok", "skipped": "warn", "failed": "error"}[status]
        page._notice(message, severity=severity)

    def work(task: Task) -> tuple[str, str | None]:
        from ..panel import RowProgress

        config, _, _ = cli.parse_wrapper_args([], directory=page.directory)
        binary = cli.resolve_real_codex(config["codex_bin"])
        outcome: tuple[str, str | None] = ("skipped", "查询已中断")

        def report(status: str, reason: str | None) -> None:
            nonlocal outcome
            label = _WAKE_LABELS[status]
            outcome = status, reason
            task.progress(f"{name} · {translate_status(label, page._lang())}")
            if status in {"pending", "sent"}:
                task.post(page._display_progress, name, RowProgress(label))

        quota.refresh_and_wake_home(
            binary, page.directory, name, stop=task.stop, verify_target=verify_target,
            expected_identity=identity if isinstance(identity, str) and identity else None,
            report=report,
        )
        return outcome

    def confirm(choice: str | None) -> None:
        if choice != "quota-confirm-wake-one":
            return
        try:
            verify_target()
        except quota.ProbeError as error:
            label = translate_status(str(error), page._lang())
            page._notice(f"{name} · {label}", severity="warn")
            return
        if submit(
            page,
            "Check & wake Home" if page._en() else "单个 Home 额度查询并唤醒",
            work, lambda result: finish(*result),
            cancellable=True, failed=lambda reason: finish("failed", reason), lane="quota",
        ):
            page._query_running = True
            label = "Checking quota for wake" if page._en() else "正在查询额度并检查唤醒资格"
            page._notice(f"{name} · {label}")
            page._update_controls()

    if page._en():
        title = f"Confirm wake · {name}"
        body = f"Check quota for {name}. If eligible, this may send hi and use quota."
        label = "Confirm wake"
    else:
        title = f"确认唤醒 · {name}"
        body = f"查询 {name} 的额度。符合条件时可能发送 hi 并消耗额度。"
        label = "确认唤醒"
    page.app.push_screen(ChoiceDialog(
        title, body, (Choice("quota-confirm-wake-one", label, "warning"),), tone="warning",
    ), confirm)


def copy_path(page: QuotaPage) -> None:
    name = page._selected_name()
    if name is None or not page._rows[name].exists:
        return
    try:
        target = home_ref(name)
        page.app.copy_to_clipboard(str(target.path))
    except (OSError, RuntimeError, ValueError):
        label = "Could not copy path. Open Home details." if page._en() else "复制路径失败，请打开 Home 详情"
        page._notice(f"{name} · {label}", severity="warn")
        return
    label = "Path sent to clipboard" if page._en() else "路径已发送到剪贴板"
    page._notice(f"{name} · {label}", severity="ok")


def extra_detail(page: QuotaPage, row: quota.QuotaRow) -> str:
    lang = page._lang()
    en = lang == "en"
    parts = []
    if row.woken_at is not None:
        prefix = "Last wake" if en else "最近唤醒"
        parts.append(f"{prefix} {timestamp_label(row.woken_at, lang)}")
    if row.limit_reason:
        parts.append(translate_status(row.limit_reason, lang))
    now = int(time.time())
    if row.exists and row.blocked_until is not None and row.blocked_until > now:
        prefix = "Retry in" if en else "距复查"
        minutes, seconds = divmod(row.blocked_until - now, 60)
        hours, minutes = divmod(minutes, 60)
        remaining = f"{hours}h {minutes}m" if hours else f"{minutes}m {seconds}s"
        parts.append(f"{prefix} {remaining}")
    return " · ".join(parts)
