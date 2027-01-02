"""Preview, apply and refresh configuration changes."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from textual.widgets import Button, Checkbox, Input, Select, Static

from codex_auto import config_edit, config_sync
from codex_auto.config_fields import GROUPS

from ..panel_common import Choice, ChoiceDialog
from ..tasks import submit
from . import config_panel_view as view
from .config_panel_fields import _ALL_TARGETS

_SAFE_ERROR_KEYS = (
    ("Persistent 模型能力无法确认", "persistent_unknown"),
    ("Persistent model capability unknown", "persistent_unknown"),
    ("目标模型的 Persistent 能力未获确认", "persistent_unverified"),
    ("Persistent model support unverified", "persistent_unverified"),
)


def _safe_config_error(error: str, lang: str) -> str | None:
    """Map known safe validation errors to fixed localized strings (no raw TOML)."""
    for marker, key in _SAFE_ERROR_KEYS:
        if marker in error:
            return view.config_text(lang, key)
    return None


class ConfigActionsMixin:
    """Preview, apply and refresh configuration changes."""

    def _handle_safe_error(self, error: str) -> None:
        safe = _safe_config_error(error, self._lang)
        if safe is not None:
            self._set_status(raw=safe, tone="status-error")
        else:
            self._set_status("failed")

    def _run(
        self,
        work: Callable[[Any], object],
        done: Callable[[Any], None],
        *,
        lane: str = "exclusive",
        preview: bool = False,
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
            # Move focus before the worker disables its triggering control. The
            # detail pane can scroll previews, including in the stacked layout.
            if self.has_focus_within and isinstance(self.app.focused, (Button, Input, Select, Checkbox)):
                target = "#config-right-pane" if preview else "#config-field-table"
                self.screen.set_focus(self.query_one(target), scroll_visible=not preview)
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
            prev = self._selected_field
            self._rebuild_table(preserve_selection=True)
            self._render_detail(reset_inputs=self._selected_field != prev)
            self._render_sync_preview()
            self._working = False
            self._set_status("review")
            self._controls()
            self.call_after_refresh(self._scroll_widget_into_view, "#config-sync-preview-section")

        self._run(work, done, lane="read", preview=True, on_error=self._handle_safe_error)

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

        self._run(work, done, lane="exclusive", on_error=self._handle_safe_error)

    def _save_preferences(self) -> None:
        enabled = self.query_one("#config-auto", Checkbox).value
        groups = self._groups()
        if not groups:
            self._set_status("empty_groups")
            self._controls()
            return
        directory = self.directory

        def saved(_result: object) -> None:
            self._enabled, self._saved_groups = enabled, groups
            self._working = False
            self._set_status("saved")
            self._controls()

        def confirm(choice: str | None) -> None:
            if choice == "config-enable":
                self._run(
                    lambda _: config_sync.save_preferences(directory, enabled, groups),
                    saved,
                    lane="exclusive",
                )

        if enabled and (not self._enabled or set(groups).difference(self._saved_groups)):
            title = self._text("expand" if self._enabled else "enable")
            self.app.push_screen(
                ChoiceDialog(
                    title,
                    self._text("warning"),
                    (Choice("config-enable", self._text("save"), "warning"),),
                ),
                confirm,
            )
        else:
            confirm("config-enable")

    def _preview_edit(self, *, clear: bool = False) -> None:
        row = self._current_row()
        if row is None or self._snapshot is None:
            return
        spec = config_edit.field_spec(row.key)
        if clear:
            parsed: object = None
        else:
            if not spec.editable:
                return
            if spec.kind in ("bool", "enum"):
                sel_val = self.query_one("#config-edit-select", Select).value
                if not isinstance(sel_val, str):
                    self._set_status("edit_invalid")
                    return
                raw_text = sel_val
            else:
                raw_text = self.query_one("#config-edit-input", Input).value
            try:
                parsed = config_edit.parse_input(row.key, raw_text)
            except ValueError as exc:
                self._clear_edit_preview()
                msg = (
                    f"{self._text('edit_invalid')} ({spec.hint('en')})"
                    if self._lang == "en"
                    else str(exc)
                )
                self._set_status(raw=msg, tone="status-error")
                self._controls()
                return

        targets = None if self._edit_target == _ALL_TARGETS else (self._edit_target,)
        directory = self.directory
        field_key = row.key
        self._edit_plan = None

        def work(_task: Any) -> config_edit.EditPlan:
            return config_edit.preview_edit(directory, field_key, parsed, targets)

        self._run(work, self._edit_ready, lane="read", preview=True, on_error=self._handle_safe_error)

    def _edit_ready(self, plan: config_edit.EditPlan) -> None:
        self._working = False
        if plan.field != self._selected_field:
            self._set_status("edit_stale")
        else:
            self._edit_plan = plan
            self._render_detail(reset_inputs=False)
            self._set_status("edit_noop" if plan.no_op else "edit_preview_ready")
            self.call_after_refresh(self._scroll_widget_into_view, "#config-edit-preview-box")
        self._controls()

    def _apply_edit(self) -> None:
        if self._edit_plan is None or self._edit_plan.no_op:
            return
        plan, self._edit_plan = self._edit_plan, None
        directory = self.directory

        def work(_task: Any) -> config_edit.ConfigSnapshot:
            config_edit.apply_edit(plan)
            return config_edit.inspect_homes(directory, GROUPS)

        def done(snap: config_edit.ConfigSnapshot) -> None:
            self._snapshot = snap
            self._clear_edit_preview()
            self._plan = None
            self._resolutions.pop(plan.field, None)
            self._source_picks.pop(plan.field, None)
            self._conflict_options.pop(plan.field, None)
            sync_box = self.query_one("#config-sync-preview", Static)
            if str(sync_box.content) and str(sync_box.content) != self._text("sync_preview_empty"):
                sync_box.add_class("stale")
            self._sync_target_options()
            self._rebuild_table(preserve_selection=True)
            self._render_detail()
            self._working = False
            self._set_status("edit_applied")
            self._controls()

        self._run(work, done, lane="exclusive", on_error=self._handle_safe_error)

    def _preview_sync_from_source(self) -> None:
        row = self._current_row()
        if row is None or self._snapshot is None:
            return
        source = self._selected_source_for(row.key)
        if not isinstance(source, str):
            return
        targets = None if self._edit_target == _ALL_TARGETS else (self._edit_target,)
        directory = self.directory
        field_key = row.key
        self._edit_plan = None

        def work(_task: Any) -> config_edit.EditPlan:
            return config_edit.preview_copy_from_home(directory, field_key, source, targets)

        self._run(work, self._edit_ready, lane="read", preview=True, on_error=self._handle_safe_error)
