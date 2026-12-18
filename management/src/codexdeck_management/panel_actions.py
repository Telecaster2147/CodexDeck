"""Managed Home configuration, membership and rotation actions."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from codex_auto.rotation import RotationState

from .homes import CreateHomeDialog, DefaultConflict, DefaultPlan, home_ref, set_default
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
