"""Managed Home configuration, membership and rotation actions."""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import replace

from rich.text import Text

from codex_auto import cli, recovery_policy, sync_settings
from codex_auto.constants import config_directory
from codex_auto.home_archive import archive_path
from codex_auto.homes import DEFAULT_HOME
from codex_auto.rotation import RotationState

from ..groups import (
    GroupChoice,
    GroupConflict,
    GroupEdit,
    GroupEditor,
    GroupNameChange,
    GroupPicker,
    apply_group,
    apply_group_name_change,
    choose_group,
    describe_group,
    group_choice,
)
from ..homes import (
    CreatedHome,
    CreateHomeDialog,
    DefaultConflict,
    DefaultPlan,
    DeletePlan,
    clear_marker,
    create_managed_home,
    describe_deletion,
    edit_settings,
    home_ref,
    remove_managed_home,
    set_default,
)
from ..panel_common import (
    Choice,
    ChoiceDialog,
    ToggleDialog,
    ToggleOption,
    render_kv_sections,
    resolve_dialog_colors,
)
from ..panel_data import (
    SWITCH,
    recent_rotation_events_text,
    timestamp_label,
    translate_blocker,
)
from ..tasks import Task


class HomeActionsMixin:
    """Managed Home configuration, membership and rotation actions."""

    def _notice_rotation_save(self, result: str, *, en: bool) -> None:
        running = "Open windows keep their Home" if en else "运行窗口保留当前 Home"
        self._notice(f"{running} · {result}", severity="ok")

    def _set_default(self) -> None:
        if self._config is None or not (name := self._selected_name()):
            return
        state = RotationState(self.directory)
        target = home_ref(name)
        plan = DefaultPlan(target, self._config.default)
        group = self._active_group if self._active_group in self._groups else None
        members = tuple(state.groups.get(group, ()))
        if group and name not in members:
            en = self._en()
            self.app.push_screen(
                ChoiceDialog(
                    f"Set default · {name}" if en else f"设为默认 · {name}",
                    f"This Home is outside group {group}." if en else f"此 Home 位于 {group} 组外。",
                    (
                        Choice("quota-only-default", "Default only" if en else "仅设为默认"),
                        Choice(
                            "quota-join-default",
                            "Join & set default" if en else "加组并设为默认",
                            "primary",
                        ),
                    ),
                ),
                lambda choice: self._apply_default(
                    replace(plan, group=group, members=members)
                    if choice == "quota-join-default" else plan,
                ) if choice else None,
            )
        else:
            self._apply_default(plan)

    def _apply_default(self, plan: DefaultPlan) -> None:
        def done(result: str | DefaultConflict) -> None:
            if isinstance(result, DefaultConflict):
                self._confirm_default(
                    result.name, plan.home.name,
                    lambda: self._apply_default(replace(plan, expected=result.name)),
                )
            else:
                self._notice_rotation_save(result, en=en)

        en = self._en()
        self._run(
            "Set default Home" if en else "设置默认 Home",
            lambda _: set_default(self.directory, plan, en=en),
            done,
            lane="config",
        )

    def _confirm_default(self, current_name: str, target: str, retry: Callable[[], None]) -> None:
        en = self._en()
        self.app.push_screen(
            ChoiceDialog(
                "Default Home changed" if en else "默认 Home 已变更",
                (
                    f"Current default is now {current_name}. Set to {target}?"
                    if en
                    else f"当前默认已变为 {current_name}。设为 {target}？"
                ),
                (Choice("quota-confirm-default", "Confirm" if en else "确认", "primary"),),
            ),
            lambda choice: retry() if choice else None,
        )

    def _create_home(self) -> None:
        if self._config is None:
            return
        state = RotationState(self.directory)
        default = self._config.default
        automatic = tuple(sorted(state.auto_join))
        self.app.push_screen(
            CreateHomeDialog(automatic),
            lambda result: self._apply_create(result[0], default if result[1] else None, automatic)
            if result else None,
        )

    def _apply_create(self, name: str, expected: str | None, automatic: tuple[str, ...]) -> None:
        def done(result: CreatedHome | DefaultConflict) -> None:
            if isinstance(result, DefaultConflict):
                self._confirm_default(
                    result.name, name, lambda: self._apply_create(name, result.name, automatic),
                )
                return
            en = self._en()
            if en:
                parts = [f"Created {result.name}"]
                if result.made_default:
                    parts.append("set as default")
                if result.joined:
                    parts.append("auto-joined " + ", ".join(result.joined))
                receipt = " · ".join(parts)
                detail = f"Log in from another terminal\n{result.login_command}"
            else:
                parts = [f"已创建 {result.name}"]
                if result.made_default:
                    parts.append("已设为默认")
                if result.joined:
                    parts.append("已自动加入 " + "、".join(result.joined))
                receipt = " · ".join(parts)
                detail = f"在其他终端登录\n{result.login_command}"
            if result.aligned:
                parts.append("indexes aligned" if en else "会话索引已对齐")
                receipt = " · ".join(parts)
            self._notice(receipt, severity="ok")
            self.app.push_screen(ChoiceDialog(receipt, detail, copy_text=result.login_command))

        self._run(
            "Create Home" if self._en() else "创建 Home",
            lambda _: create_managed_home(self.directory, name, expected, expected_groups=automatic),
            done,
        )

    def _delete_home(self) -> None:
        if not (name := self._selected_name()):
            return
        home = home_ref(name)
        self._run(
            "Inspect Home" if self._en() else "检查 Home 内容",
            lambda _: describe_deletion(self.directory, home),
            self._confirm_deletion,
        )

    def _confirm_deletion(self, plan: DeletePlan) -> None:
        en = self._en()
        name = plan.home.name
        self.app.push_screen(
            ChoiceDialog(
                f"Remove Home · {name}" if en else f"移除 Home · {name}",
                "Keep a private archive or permanently delete local files. Shared sessions stay."
                if en else "归档保留整个目录（不释放空间），或彻底删除本地数据。共享会话正文保留。",
                (
                    Choice("quota-archive", "Archive" if en else "归档保留", "warning"),
                    Choice("quota-purge", "Delete" if en else "彻底删除", "error"),
                ),
            ),
            lambda choice: self._confirm_method(plan, retire=choice == "quota-archive")
            if choice in {"quota-purge", "quota-archive"} else None,
        )

    def _confirm_method(self, plan: DeletePlan, *, retire: bool) -> None:
        en = self._en()
        name = plan.home.name
        if en:
            groups = ", ".join(plan.groups) or "None"
            empty = f"\nGroups to remove · {', '.join(plan.empty_groups)}" if plan.empty_groups else ""
            relationships = ", ".join(plan.shared) or "No matching shared links"
            reset = f"\nDefault Home will reset to {DEFAULT_HOME}." if plan.default else ""
            detail = (
                f"Private archive · {archive_path(plan.home.path)}\n"
                "Login files stay in the private archive. Verify references to the original path."
                if retire else "Permanently deletes local files including login, images, skills, caches and indexes. "
                "Checks active usage and protects shared history & Goals before deletion."
            )
            explanation = f"{detail}\nShared session dirs · {relationships}\nAffected groups · {groups}{empty}{reset}"
            title = f"{'Archive' if retire else 'Delete'} Home · {name}"
            btn_label = "Archive" if retire else "Delete"
        else:
            groups = "、".join(plan.groups) or "无"
            empty = f"\n删除空组 · {'、'.join(plan.empty_groups)}" if plan.empty_groups else ""
            relationships = "、".join(plan.shared) or "无符合规则的共享链接"
            reset = f"\n默认 Home 将恢复为 {DEFAULT_HOME}。" if plan.default else ""
            detail = (
                f"私有归档 · {archive_path(plan.home.path)}\n"
                "登录文件保存在私有归档中。依赖原路径的引用需要复核。"
                if retire else "将彻底删除本地配置、登录态、图片、技能、缓存和独立索引。删除前检查使用状态并保护历史与 Goal。"
            )
            explanation = f"{detail}\n共享会话目录 · {relationships}\n受影响的轮换组 · {groups}{empty}{reset}"
            title = f"{'归档' if retire else '删除'} Home · {name}"
            btn_label = "归档" if retire else "删除"
        self.app.push_screen(
            ChoiceDialog(
                title,
                explanation + "\n" + plan.inventory.describe(english=en, retire=retire, purge=not retire),
                (Choice("quota-confirm-delete", btn_label, "warning" if retire else "error"),),
                confirm_name=name,
                tone="warning" if retire else "error",
            ),
            lambda choice: self._run(
                title, lambda _: remove_managed_home(self.directory, plan, retire=retire, en=en),
            ) if choice else None,
        )

    def _activate(self) -> None:
        if self._view and self._view.group in self._groups:
            state = RotationState(self.directory)
            choice = group_choice(state, self._view.group)
            if state.selected != self._config.selected or choice.group.members != self._groups[self._view.group]:
                raise ValueError(
                    "Group members changed. Refresh and try again."
                    if self._en() else "组成员已变更，请刷新后重试"
                )
            self._handle_group(choice)

    def _editor(self, name: str | None) -> None:
        self.app.push_screen(GroupEditor(name, RotationState(self.directory)), self._prepare_group)

    def _pick_group(self) -> None:
        state = RotationState(self.directory)
        self.app.push_screen(
            GroupPicker(state, os.environ.get("CODEX_AUTO_HOME_GROUP"),
                        summaries={name or "": data for name, data in self._group_views.items()}),
            self._handle_group,
        )

    def _handle_group(self, result: GroupChoice | GroupEdit | GroupNameChange | tuple | None) -> None:
        en = self._en()
        if isinstance(result, GroupChoice):
            def selected(message):
                self._following = True
                self.refresh_page()
                self._notice(message, severity="ok")
            self._run(
                "Select rotation group" if en else "选择轮换组",
                lambda _: choose_group(self.directory, result, en=en),
                selected,
                lane="config",
            )
        elif isinstance(result, GroupEdit):
            self._prepare_group(result)
        elif isinstance(result, GroupNameChange):
            def renamed(message):
                self.browse_group(result.name)
                self._notice(message, severity="ok")
            self._run(
                "Save rotation group" if en else "保存轮换组",
                lambda _: apply_group_name_change(self.directory, result, en=en),
                renamed,
                lane="config",
            )
        elif result is not None:
            self.app.push_screen(GroupEditor(*result), self._prepare_group)

    def _prepare_group(self, edit: GroupEdit | None) -> None:
        if edit is None:
            return
        if edit.value is not None:
            self._apply_group(edit)
            return
        lang = self._lang()
        en = lang == "en"
        self.app.push_screen(
            ChoiceDialog(
                f"Delete Group · {edit.name}" if en else f"删除轮换组 · {edit.name}",
                describe_group(edit.expected, lang=lang),
                (Choice("quota-delete-group", "Delete group" if en else "删除组", "error"),),
                confirm_name=edit.name,
                tone="error",
            ),
            lambda choice: self._apply_group(edit) if choice else None,
        )

    def _apply_group(self, edit: GroupEdit) -> None:
        def done(result: str | GroupConflict) -> None:
            if isinstance(result, GroupConflict):
                lang = self._lang()
                current_en = lang == "en"
                cur_label = "Current" if current_en else "当前"
                sub_label = "Submitted" if current_en else "此次提交"
                self.app.push_screen(
                    ChoiceDialog(
                        f"Group changed · {edit.name}" if current_en else f"轮换组已变更 · {edit.name}",
                        f"{cur_label} · {describe_group(result.current, lang=lang)}\n"
                        f"{sub_label} · {describe_group(edit.value, lang=lang)}",
                        (Choice("quota-group-overwrite", "Overwrite" if current_en else "确认覆盖", "warning"),),
                        tone="warning",
                    ),
                    lambda choice: self._apply_group(replace(edit, expected=result.current))
                    if choice else None,
                )
            elif edit.value is None:
                self._notice(result, severity="ok")
            else:
                if edit.expected is None:
                    self.browse_group(edit.name)
                self._notice_rotation_save(result, en=en)

        en = self._en()
        self._run(
            "Save rotation group" if en else "保存轮换组",
            lambda _: apply_group(self.directory, edit, en=en),
            done,
            lane="config",
        )

    def _toggle_rotation(self) -> None:
        def toggle(_: Task) -> str:
            with edit_settings(self.directory) as values:
                enabled = values.get(SWITCH, "1").strip().lower() in {"0", "false", "no", "off"}
                values[SWITCH] = "1" if enabled else "0"
            if self._en():
                result = "Auto-rotate enabled" if enabled else "Auto-rotate disabled"
                if SWITCH in os.environ or os.environ.get("CODEX_NO_AUTO_SWITCH") == "1":
                    result += " · env override active"
            else:
                result = "已开启自动轮换" if enabled else "已关闭自动轮换"
                if SWITCH in os.environ or os.environ.get("CODEX_NO_AUTO_SWITCH") == "1":
                    result += " · 环境覆盖仍生效"
            return result

        self._run("Toggle auto-rotation" if self._en() else "设置自动轮换", toggle, lane="config")

    def _clear_marker(self) -> None:
        if not (name := self._selected_name()):
            return
        target = home_ref(name)
        expected = RotationState(self.directory).quota_version(name)
        en = self._en()
        if not expected[1]:
            self._notice(f"{name} has no quota marker" if en else f"{name} 没有额度标记")
            return
        self.app.push_screen(
            ChoiceDialog(
                f"Clear quota marker · {name}" if en else f"清除额度标记 · {name}",
                (
                    "Auto-rotation will re-evaluate this Home after clearing."
                    if en
                    else "清除后自动轮换会重新评估此 Home。"
                ),
                (Choice("quota-confirm-clear", "Clear" if en else "清除", "warning"),),
                tone="warning",
            ),
            lambda choice: self._run(
                "Clear quota marker" if en else "清除额度标记",
                lambda _: clear_marker(self.directory, target, expected, en=en),
            ) if choice else None,
        )

    def _history(self) -> None:
        lang = self._lang()
        title = "Rotation History" if lang == "en" else "轮换记录"
        colors = resolve_dialog_colors(self)
        self.app.push_screen(ChoiceDialog(
            title,
            recent_rotation_events_text(self.directory, self._selected_name(), lang=lang, colors=colors),
        ))

    def _settings(self) -> None:
        if not self._config:
            return
        config = self._config
        view = self._view
        state = RotationState(self.directory)
        lang = self._lang()
        en = lang == "en"
        colors = resolve_dialog_colors(self)
        primary = colors["primary"] or "bold"
        success = colors["success"] or "bold"
        warning = colors["warning"] or "bold"
        error = colors["error"] or "bold"
        muted = colors["muted"] or "dim"
        batch = "No probe yet" if en else "暂无记录"
        batch_style = muted
        view = self._group_views.get(self._active_group)
        if view is not None and view.checked_at is not None:
            batch = timestamp_label(view.checked_at, lang)
            batch_style = "bold"
            if view.batch_confirmed is not None and view.batch_total is not None:
                lbl = "confirmed" if en else "已确认"
                batch += f" · {lbl} {view.batch_confirmed}/{view.batch_total}"
            if view.batch_interrupted:
                batch += " · interrupted" if en else " · 已中断"
                batch_style = warning
        group = view.group if view else None
        order = " → ".join(state.groups.get(group, ())) or ("Not set" if en else "未设置")
        options, _, _ = cli.parse_wrapper_args([], directory=self.directory)
        binary_ok = True
        try:
            binary = cli.resolve_real_codex(options["codex_bin"])
        except (OSError, ValueError):
            binary = "Executable not found" if en else "未找到可执行程序"
            binary_ok = False

        enabled = cli.align_new_home(self.directory)
        sync_active = sync_settings.enabled(self.directory)
        sync_line = sync_settings.status_label(self.directory, en=en)
        if en:
            title = "Auto Info"
            label = "Auto-align new Homes: On" if enabled else "Auto-align new Homes: Off"
            align_value = Text("On" if enabled else "Off (manual)", style=success if enabled else muted)
            explanation = (
                "Automatically copies main Home session indexes when creating a new Home "
                "(if off, align later in F4)."
            )
            sync_label = "Auto session sync"
            sync_toggle = "Toggle session sync"
            status_text = (
                Text(translate_blocker(config.blocker, lang), style=warning)
                if config.blocker
                else Text("Ready (local interactive session)", style=success)
            )
            sections = (
                ("Sync & Alignment", (
                    (sync_label, Text(sync_line, style=success if sync_active else muted)),
                    ("", Text(sync_settings.visibility_notice(en=True), style=muted)),
                    ("Auto-align new Homes", align_value),
                    ("", Text(explanation, style=muted)),
                )),
                ("Rotation Status", (
                    ("Default Home", config.default),
                    ("Env launch Home", Text(config.launch_home or "unmanaged",
                                             style="bold" if config.launch_home else muted)),
                    ("Saved group", Text(config.selected or "None",
                                         style="bold" if config.selected else muted)),
                    ("Effective group", Text(group or "None",
                                             style=f"bold {primary}" if group else muted)),
                    ("Rotation order", Text(order, style="" if state.groups.get(group) else muted)),
                    ("Saved auto-rotate", Text("On" if config.saved_switch else "Off",
                                               style=success if config.saved_switch else muted)),
                    ("Effective auto-rotate", Text(
                        "On" if config.switch_enabled else "Off",
                        style=success if config.switch_enabled else (warning if config.saved_switch else muted),
                    )),
                    ("Status", status_text),
                    ("Env overrides", Text(", ".join(config.overrides) or "None",
                                           style=warning if config.overrides else muted)),
                    ("Last probe", Text(batch, style=batch_style)),
                )),
                ("Local Paths & Binary", (
                    ("Config dir", Text(str(config_directory(self.directory)), style=muted)),
                    ("State dir", Text(str(self.directory), style=muted)),
                    ("Native Codex", Text(str(binary), style=muted if binary_ok else error)),
                )),
            )
        else:
            title = "环境与对齐"
            label = "新建 Home 自动补索引：开" if enabled else "新建 Home 自动补索引：关"
            align_value = Text("开" if enabled else "关（手动）", style=success if enabled else muted)
            explanation = (
                "新建 Home 时自动从主 Home 复制历史会话索引（关闭时仅新建空目录，可在 F4 补齐）。"
            )
            sync_label = "自动会话同步"
            sync_toggle = "切换会话同步"
            status_text = (
                Text(config.blocker, style=warning)
                if config.blocker
                else Text("就绪（本地交互会话）", style=success)
            )
            sections = (
                ("同步与对齐开关", (
                    (sync_label, Text(sync_line, style=success if sync_active else muted)),
                    ("", Text(sync_settings.visibility_notice(en=False), style=muted)),
                    ("新建 Home 自动补索引", align_value),
                    ("", Text(explanation, style=muted)),
                )),
                ("当前轮换状态", (
                    ("默认 Home", config.default),
                    ("环境启动 Home", Text(config.launch_home or "未管理",
                                           style="bold" if config.launch_home else muted)),
                    ("保存选组", Text(config.selected or "未选择",
                                      style="bold" if config.selected else muted)),
                    ("有效轮换组", Text(group or "未选择",
                                        style=f"bold {primary}" if group else muted)),
                    ("轮换顺序", Text(order, style="" if state.groups.get(group) else muted)),
                    ("保存自动轮换", Text("开" if config.saved_switch else "关",
                                          style=success if config.saved_switch else muted)),
                    ("有效自动轮换", Text(
                        "开" if config.switch_enabled else "关",
                        style=success if config.switch_enabled else (warning if config.saved_switch else muted),
                    )),
                    ("运行条件", status_text),
                    ("环境覆盖", Text("、".join(config.overrides) or "无",
                                      style=warning if config.overrides else muted)),
                    ("最近查询", Text(batch, style=batch_style)),
                )),
                ("本地路径与程序", (
                    ("配置目录", Text(str(config_directory(self.directory)), style=muted)),
                    ("状态目录", Text(str(self.directory), style=muted)),
                    ("原生 Codex", Text(str(binary), style=muted if binary_ok else error)),
                )),
            )

        def toggle(choice: str | None) -> None:
            if choice == "quota-recovery-policy":
                self._recovery_settings()
                return
            if choice == "quota-toggle-session-sync":
                def save_sync(_: Task) -> str:
                    active = sync_settings.toggle(self.directory)
                    if en:
                        return "Auto session sync enabled" if active else "Auto session sync disabled"
                    return "已开启自动会话同步" if active else "已关闭自动会话同步"

                sync_title = "Auto session sync" if en else "自动会话同步"
                self._run(sync_title, save_sync, lane="config")
                return
            if choice != "quota-toggle-align":
                return

            def save(_: Task) -> str:
                cli.set_new_home_alignment(self.directory, not enabled)
                if en:
                    return "Auto-align new Homes disabled" if enabled else "Auto-align new Homes enabled"
                return "已关闭新建 Home 自动补索引" if enabled else "已开启新建 Home 自动补索引"

            self._run("Auto-align new Homes" if en else "新建 Home 自动补索引", save, lane="config")

        self.app.push_screen(ChoiceDialog(
            title,
            render_kv_sections(sections, colors),
            (
                Choice("quota-toggle-align", label, "primary"),
                Choice("quota-toggle-session-sync", sync_toggle),
                Choice("quota-recovery-policy", "Recovery" if en else "恢复策略"),
            ),
        ), toggle)

    def _recovery_settings(self) -> None:
        en = self._en()
        title = "Recovery policy" if en else "恢复策略"
        explanation = (
            "Automatic recovery requires verified interruption, thread and turn evidence."
            if en else "自动续跑始终需要核实中断、线程和回合证据。"
        )
        descriptions = (
            {
                "resume_persistent": "Resume Persistent sessions when quota interrupts a verified turn.",
                "allow_downgrade": "Allow falling back to non-Persistent mode if target lacks support.",
                "preserve_model": "Prefer keeping the original model when compatible on the target.",
                "review_children": "Check child-agent status before handing off the main session.",
            }
            if en
            else {
                "resume_persistent": "额度中断且核实回合证据后，自动续跑 Persistent 会话。",
                "allow_downgrade": "目标环境不支持 Persistent 时，允许降级为普通模式续跑。",
                "preserve_model": "目标支持时优先保留原会话模型，避免静默切换。",
                "review_children": "交接主会话前先核查子代理状态，减少误提醒。",
            }
        )
        rows = recovery_policy.rows(self.directory, en=en)
        options = tuple(
            ToggleOption(
                key=f"recovery-{name}",
                label=label,
                description=descriptions.get(name, ""),
                value=status in {"开", "On"},
            )
            for name, label, status in rows
        )

        def on_toggle(option_id: str, requested: bool, callback: Callable[[bool | None, str], None]) -> None:
            name = option_id.removeprefix("recovery-")
            label = next(lbl for key, lbl, _ in rows if key == name)

            def save(_: Task) -> bool:
                return recovery_policy.set_enabled(self.directory, name, requested)

            def applied(enabled: bool) -> None:
                status = ("On" if enabled else "Off") if en else ("开" if enabled else "关")
                msg = f"{label} · {status}"
                self._notice(msg, severity="ok")
                callback(enabled, msg)

            def rejected() -> None:
                callback(None, f"{label} · " + ("Not saved" if en else "未保存"))

            self._run(title, save, applied, lane="config", on_rejected=rejected)

        self.app.push_screen(ToggleDialog(title, Text(explanation, style="dim"), options, on_toggle))
