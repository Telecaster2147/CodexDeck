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

    def _preview_sync(self) -> None:
        groups = self._groups()
        if not groups:
            self._set_status("empty_groups")
            self._controls()
            return
        group_set = set(groups)
        resolutions = {
            field: source
            for field, source in self._resolutions.items()
            if config_edit.field_spec(field).group in group_set
        }
        directory = self.directory
        self._plan = None

        def work(_task: Any) -> tuple[config_edit.ConfigSnapshot, config_sync.Plan]:
            snap = config_edit.inspect_homes(directory, GROUPS)
            plan = config_sync.preview(directory, groups, resolutions)
            return snap, plan

        def done(result: tuple[config_edit.ConfigSnapshot, config_sync.Plan]) -> None:
            snap, plan = result
            self._snapshot = snap
            self._conflict_options.clear()
            for field, homes in plan.conflicts.items():
                self._conflict_options[field] = {
                    home: home in plan.deletions.get(field, ()) for home in homes
                }
                if self._resolutions.get(field) not in self._conflict_options[field]:
                    self._resolutions.pop(field, None)
            self._plan = plan
            self._sync_target_options()
            self._rebuild_table(preserve_selection=True)
            self._render_detail(reset_inputs=False)
            self._render_sync_preview()
            self._working = False
            self._set_status("review")
            self._controls()
            self.call_after_refresh(self._scroll_widget_into_view, "#config-sync-preview-section")

        self._run(work, done, lane="read")

    def _apply_sync(self) -> None:
        if self._plan is None:
            return
        plan, self._plan = self._plan, None
        directory = self.directory

        def work(_task: Any) -> config_edit.ConfigSnapshot:
            config_sync.apply(plan)
            return config_edit.inspect_homes(directory, GROUPS)

        def done(snap: config_edit.ConfigSnapshot) -> None:
            self._snapshot = snap
            self._revealed_field = None
            self._clear_sync_preview()
            self._clear_edit_preview()
            self._sync_target_options()
            self._rebuild_table(preserve_selection=True)
            self._render_detail()
            self._working = False
            self._set_status("applied")
            self._controls()

        self._run(work, done, lane="exclusive")
