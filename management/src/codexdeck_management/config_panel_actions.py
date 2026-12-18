"""Preview, apply and refresh configuration changes."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from codex_auto import config_edit, config_sync
from codex_auto.config_fields import GROUPS

from . import config_panel_view as view
from .tasks import submit


class ConfigActionsMixin:
    """Preview, apply and refresh configuration changes."""

    def _run(
        self,
        work: Callable[[Any], object],
        done: Callable[[Any], None],
        *,
        lane: str = "exclusive",
        on_error: Callable[[str], None] | None = None,
    ) -> None:
        def failed(error: str) -> None:
            self._working = False
            if on_error is not None:
                on_error(error)
            else:
                self._set_status("failed")
            self._controls()

        if submit(self, view.CONFIG_TITLE[self._lang], work, done, failed=failed, lane=lane):
            self._working = True
            self._set_status("working")
            self._controls()
        else:
            self._set_status("busy")

    def refresh_snapshot(self) -> None:
        if self._working:
            return
        directory = self.directory

        def work(_task: Any) -> tuple[bool, tuple[str, ...], config_edit.ConfigSnapshot]:
            enabled, saved_groups = config_sync.preferences(directory)
            snap = config_edit.inspect_homes(directory, GROUPS)
            return enabled, saved_groups, snap

        def done(result: tuple[bool, tuple[str, ...], config_edit.ConfigSnapshot]) -> None:
            enabled, saved_groups, snap = result
            self._available = True
            self._enabled, self._saved_groups = enabled, saved_groups
            self._snapshot = snap
            self._revealed_field = None
            self._clear_edit_preview()
            self._sync_target_options()
            self._rebuild_table(preserve_selection=True)
            self._render_detail()
            self._working = False
            self._set_status("ready" if self._groups() else "empty_groups")
            self._controls()

        self._run(work, done, lane="read")
