"""Maintenance plan confirmation dialog."""

from __future__ import annotations

from textual.binding import Binding
from textual.screen import ModalScreen
from textual.widgets import Input

from .maintenance_summary import _app_lang, _info_only_plan, _readonly_plan, _zero_target_plan


class PlanScreen(ModalScreen[str]):

    CSS_PATH = "maintenance.tcss"

    BINDINGS = [
        Binding("escape", "cancel", "返回", show=False),
        Binding("r", "retry", "重新预览", show=False),
    ]

    def __init__(self, plans: list[dict], phrase: str, *, lang: str | None = None):
        super().__init__()
        self.plans = plans
        self._explicit_lang = lang
        self.blocked = any(item["issues"] for item in plans)
        self.readonly = all(_readonly_plan(item) for item in plans)
        self.no_targets = (
            not self.blocked
            and not all(_info_only_plan(item) for item in plans)
            and all(_zero_target_plan(item) for item in plans)
        )
        self.phrase = "" if self.readonly else phrase

    def _lang(self) -> str:
        return _app_lang(self, self._explicit_lang)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "retry" and isinstance(self.focused, Input):
            return False
        return True

    def action_cancel(self) -> None:
        self.dismiss("cancel")

    def action_retry(self) -> None:
        self.dismiss("retry")
