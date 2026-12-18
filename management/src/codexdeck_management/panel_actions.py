"""Managed Home configuration, membership and rotation actions."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from codex_auto.rotation import RotationState

from .homes import (
    CreatedHome,
    CreateHomeDialog,
    DefaultConflict,
    DefaultPlan,
    DeletePlan,
    create_managed_home,
    describe_deletion,
    home_ref,
    set_default,
)
from .panel_common import Choice, ChoiceDialog


class HomeActionsMixin:
    """Managed Home configuration, membership and rotation actions."""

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
                self._notice(result, severity="ok")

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
