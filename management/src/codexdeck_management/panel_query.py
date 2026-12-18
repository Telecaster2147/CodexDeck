"""Quota refresh, wake confirmation and batch execution."""

from __future__ import annotations

from dataclasses import dataclass

from codex_auto import cli, quota

from .homes import home_ref, verify_home
from .panel_common import Choice, ChoiceDialog
from .panel_data import query_stopped, translate_status
from .panel_tabs import update_tabs
from .tasks import Task, busy, notify_busy, submit


@dataclass
class RowProgress:
    label: str
    reason: str = ""
    changed: str = ""
    expires_at: float | None = None


@dataclass(frozen=True)
class BatchResult:
    confirmed: frozenset[str]
    total: int
    stopped: bool
    wake_error: str | None = None
    version: tuple[int, int] | None = None


def _view_scope(view: quota.QuotaView) -> tuple[str | None, frozenset[str]]:
    return view.group, frozenset(row.name for row in view.rows if row.in_scope)


class QuotaQueryMixin:
    """Quota refresh, wake confirmation and batch execution."""

    def _refresh_one(self) -> None:
        name = self._selected_name()
        if not name or busy(self, lane="quota") or not self._rows[name].exists:
            return
        target = home_ref(name)

        def query(task: Task) -> None:
            config, _, _ = cli.parse_wrapper_args([], directory=self.directory)
            binary = cli.resolve_real_codex(config["codex_bin"])
            # Pin the selected directory through the read and cache commit.
            with quota.quota_probe_lock(self.directory, stop=task.stop, wait=False) as acquired:
                task.checkpoint()
                if not acquired:
                    raise quota.ProbeError("已有额度查询或 Home 操作正在进行，请稍后重试")
                verify_home(target)
                result = quota._refresh_home(
                    binary, self.directory, name, stop=task.stop, verify_target=lambda: verify_home(target),
                )
                if result.reason:
                    raise quota.ProbeError(result.reason)
                # Single-Home probes never dispatch a wake or publish a batch receipt.

        def finish(error: str = "") -> None:
            self._query_running = False
            if query_stopped(error):
                self.refresh_page()
                self._display_progress(name, RowProgress("查询已停止"))
                self._notice(f"{name} · {translate_status('查询已停止', self._lang())}")
                return
            if not error:
                self._progress.pop(name, None)
                if self._batch_confirmed is not None:
                    self._batch_confirmed = self._batch_confirmed.union({name})
            self.refresh_page()
            if error:
                self._notice(f"{name} · {translate_status(error, self._lang())}", severity="warn")
            else:
                label = "Quota refreshed" if self._en() else "额度已刷新"
                self._notice(f"{name} · {label}", severity="ok")

        if submit(
            self, "Check Home quota" if self._en() else "单个 Home 额度查询", query, lambda _: finish(),
            cancellable=True, failed=finish, lane="quota",
        ):
            self._query_running = True
            label = "Checking quota" if self._en() else "正在查询额度"
            self._notice(f"{name} · {label}")
            self._update_controls()

    def _confirm_wake(self) -> None:
        en = self._en()
        if busy(self, lane="quota"):
            notify_busy(self)
            return
        if self._view is None:
            self._notice("Loading Homes" if en else "正在加载 Home", severity="warn")
            return
        if en:
            title = "Confirm query and wake"
            detail = (
                'Waking sends a "hi" message to eligible Homes to start a new 5h quota window '
                "and may consume a small amount of quota.\n\n"
                "Use Refresh (r) to check quota without sending messages."
            )
            label = "Confirm wake"
        else:
            title = "确认查询并唤醒"
            detail = (
                "唤醒会向符合条件的 Home 发送一条 hi 消息，以提前开启新的 5h 额度窗口，"
                "这可能会消耗少量额度。\n\n"
                "若只需查看剩余额度，请使用「只查额度」(r)。"
            )
            label = "确认唤醒"
        expected = _view_scope(self._view)
        target = self._view.group or ("All Homes" if en else "全部 Home")
        count = sum(r.exists and r.in_scope for r in self._view.rows)
        detail = f"{target} · {count} Home\n{detail}"

        def confirm(choice):
            if choice != "quota-confirm-wake":
                return
            self.refresh_page()
            if not self._view or _view_scope(self._view) != expected:
                self._notice("Scope changed. Retry." if en else "查询范围已变化，请重新确认", severity="warn")
                return
            self._start_query(True)

        self.app.push_screen(
            ChoiceDialog(
                title,
                detail,
                (Choice("quota-confirm-wake", label, "warning"),),
                tone="warning",
            ),
            confirm,
        )

    def _start_query(self, wake: bool) -> None:
        en = self._en()
        if busy(self, lane="quota"):
            notify_busy(self)
            return
        if self._view is None:
            self._notice("Loading Homes" if en else "正在加载 Home", severity="warn")
            return
        scope = _view_scope(self._view)
        group = self._view.group
        targets = tuple(row.name for row in self._view.rows if row.exists and row.in_scope)
        if self._view.issue or not targets:
            self._notice("No targets" if en else "无可查询目标，请选择有效的组或全部 Home", severity="warn")
            return
        self._query_target = f"{group or ('All' if en else '全部')} ({len(targets)})"
        update_tabs(self)
        self._query_running = True
        self._progress.clear()
        for row in self._rows.values():
            self._update_row_cells(row)

        def finished(result: BatchResult) -> None:
            self._query_running = False
            self._query_target = ""
            current_version = self._batch_file_version()
            is_current = result.version is not None and result.version == current_version
            if is_current:
                self._batch_version = result.version
                self._batch_confirmed = result.confirmed
                self._batch_scope = scope
            for progress in self._progress.values():
                progress.changed = ""
            self.refresh_page()
            en_now = self._en()
            if result.stopped:
                label = translate_status("查询已停止", self._lang())
                sev = ""
            elif len(result.confirmed) != result.total:
                label = "Partial query complete" if en_now else "部分查询完成"
                sev = "warn"
            elif result.total:
                label = "Query complete" if en_now else "查询完成"
                sev = "ok"
            else:
                label = "No Homes to probe" if en_now else "没有可查询的 Home"
                sev = "warn"
            label += " · " + (group or ("All" if en_now else "全部"))
            if en_now:
                err = translate_status(result.wake_error, "en") if result.wake_error else ""
                suffix = f" · wake incomplete · {err}" if err else ""
                self._notice(f"{label} · confirmed {len(result.confirmed)}/{result.total}{suffix}", severity=sev)
            else:
                suffix = f" · 唤醒未完成 · {result.wake_error}" if result.wake_error else ""
                self._notice(f"{label} · 已确认 {len(result.confirmed)}/{result.total}{suffix}", severity=sev)

        def failed(message: str) -> None:
            self._query_running = False
            self._query_target = ""
            self.refresh_page()
            if query_stopped(message):
                self._notice(translate_status("查询已停止", self._lang()))
                return
            prefix = "Query failed" if self._en() else "查询未完成"
            self._notice(f"{prefix} · {translate_status(message, self._lang())}", severity="error")

        task_title = (
            ("Quota query & wake" if wake else "Quota query")
            if en
            else ("额度查询并唤醒" if wake else "额度查询")
        )
        started = submit(
            self, task_title,
            lambda task: self._query(task, wake, group, targets, en=en),
            finished, cancellable=True, failed=failed, lane="quota",
        )
        self._query_running = started
        if not started:
            self._query_target = ""
            update_tabs(self)
        if started:
            self._notice(
                "Querying · preserving previous totals" if en else "正在查询 · 保留上次合计",
            )
        self._update_controls()
