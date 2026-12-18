"""Quota refresh, wake confirmation and batch execution."""

from __future__ import annotations

from dataclasses import dataclass

from codex_auto import cli, quota

from .homes import home_ref, verify_home
from .panel_data import query_stopped, translate_status
from .tasks import Task, busy, submit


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
