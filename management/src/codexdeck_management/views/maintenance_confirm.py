"""Maintenance plan confirmation dialog."""

from __future__ import annotations

from pathlib import Path

from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Static

from .. import maintenance_backend as backend
from ..i18n import MAINT, op_label
from ..sessions import fmt_size
from .maintenance_guidance import next_steps
from .maintenance_history_view import HISTORY_TOOLS, RECOVERY_TOOL
from .maintenance_summary import (
    _app_lang,
    _collect_protected,
    _format_plan_cli,
    _format_step_detail,
    _info_only_plan,
    _is_monochrome,
    _plan_metrics,
    _readonly_plan,
    _theme_colors,
    _zero_target_plan,
)


class PlanScreen(ModalScreen[str]):

    CSS_PATH = Path(__file__).parents[1] / "maintenance.tcss"

    BINDINGS = [
        Binding("escape", "cancel", "返回", show=False),
        Binding("r", "retry", "重新预览", show=False),
        Binding("pageup", "page_plan(-1)", "Page up", show=False),
        Binding("pagedown", "page_plan(1)", "Page down", show=False),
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

    def action_page_plan(self, direction: int) -> None:
        body = self.query_one("#plan-body", VerticalScroll)
        if direction < 0:
            body.scroll_page_up(animate=False)
        else:
            body.scroll_page_down(animate=False)

    def compose(self) -> ComposeResult:
        lang = self._lang()
        strings = MAINT[lang]
        metrics = _plan_metrics(self.plans)

        if self.blocked:
            badge_label, badge_class = strings["badge_blocked"], "badge-blocked"
        elif self.no_targets:
            badge_label, badge_class = strings["badge_noop"], "badge-readonly"
        elif self.readonly:
            badge_label, badge_class = strings["badge_readonly"], "badge-readonly"
        elif self.phrase:
            badge_label, badge_class = strings["badge_confirm"], "badge-confirm"
        else:
            badge_label, badge_class = strings["badge_ready"], "badge-ready"

        summary_parts = [
            strings["summary_steps"].format(count=metrics["steps"]),
            strings["summary_homes"].format(count=metrics["homes"]),
        ]
        if all(plan["step"]["op"] not in (*HISTORY_TOOLS, RECOVERY_TOOL) for plan in self.plans):
            summary_parts.extend([
                strings["summary_targets"].format(count=metrics["targets"]),
                strings["summary_files"].format(count=metrics["files"]),
                strings["summary_reclaim"].format(size=fmt_size(metrics["bytes"])),
            ])
        summary_text = Text(" · ".join(summary_parts))

        blockers = [
            issue
            for item in self.plans
            for issue in item.get("issues", [])
        ]
        protected = _collect_protected(self.plans, self.readonly, lang)

        colors = _theme_colors(self)
        with Vertical(id="plan-dialog"):
            with Horizontal(id="plan-header"):
                yield Static(strings["plan_title"], classes="plan-title")
                yield Static(badge_label, id="plan-badge", classes=badge_class, markup=False)
            yield Static(
                "PgUp/PgDn scroll · Tab to buttons · Enter"
                if lang == "en" else "PgUp/PgDn 翻页 · Tab 选按钮 · Enter 确定",
                id="plan-keys",
            )
            with VerticalScroll(id="plan-body"):
                yield Static(summary_text, id="plan-summary")
                tips = next_steps(self.plans, lang)
                if self.no_targets:
                    if all(p["step"]["op"] in backend.PRUNE | {"delete", "prune-subagents"}
                           for p in self.plans):
                        tips.insert(0, "No eligible sessions to delete." if lang == "en" else "本次没有可删除的会话。")
                    elif not tips:
                        tips.insert(0, strings["noop_note"])
                if tips:
                    yield Static(Text("\n".join(tips)), id="plan-next", classes="plan-protected-item")
                if blockers:
                    with Vertical(id="plan-blockers"):
                        yield Static(strings["blockers_title"], id="plan-blockers-title", markup=False)
                        for issue in dict.fromkeys(blockers):
                            yield Static(f"✗ {issue}", classes="plan-blocker-item", markup=False)
                if protected:
                    with Vertical(id="plan-protected"):
                        yield Static(strings["protected_title"], id="plan-protected-title", markup=False)
                        for line in protected:
                            yield Static(line, classes="plan-protected-item", markup=False)
                if self.phrase and not self.blocked:
                    yield Static(
                        strings["phrase_prompt"].format(phrase=self.phrase),
                        id="plan-phrase-prompt",
                        markup=False,
                    )
                for idx, plan in enumerate(self.plans, 1):
                    op = plan["step"]["op"]
                    step_badge = (
                        strings["badge_blocked"]
                        if plan.get("issues")
                        else (
                            strings["badge_readonly"]
                            if _info_only_plan(plan)
                            else (
                                strings["badge_noop"]
                                if _zero_target_plan(plan)
                                else strings["badge_ready"]
                            )
                        )
                    )
                    with Vertical(classes="plan-step-card"):
                        yield Static(
                            f"{idx}. {op_label(op, lang)}  {step_badge}",
                            classes="plan-step-title",
                            markup=False,
                        )
                        yield Static(_format_step_detail(plan, lang, colors=colors), classes="plan-step-detail")
                        if cli_text := _format_plan_cli(plan, lang):
                            yield Static(cli_text, classes="plan-cli", markup=False)
            if self.phrase:
                with Horizontal(id="plan-phrase-row", classes="blocked" if self.blocked else ""):
                    yield Static(
                        strings["phrase_input"], id="plan-phrase-label",
                    )
                    yield Input(placeholder=self.phrase, id="plan-phrase", disabled=self.blocked)
                    yield Static(strings["phrase_locked"], id="plan-phrase-state", markup=False)
            with Horizontal(classes="plan-buttons"):
                yield Button(f"{strings['btn_cancel']} (Esc)", id="plan-cancel")
                yield Button(f"{strings['btn_retry']} (r)", id="plan-retry")
                yield Button(
                    strings["btn_apply"],
                    id="plan-apply",
                    variant="warning",
                    disabled=self.blocked or self.readonly or bool(self.phrase),
                )

    def on_mount(self) -> None:
        self._update_size_class(self.app.size.width)
        if self.phrase and not self.blocked:
            self.query_one("#plan-phrase", Input).focus()
        else:
            self.query_one("#plan-cancel", Button).focus()

    def on_resize(self, event: events.Resize) -> None:
        self._update_size_class(event.size.width)

    def _update_size_class(self, width: int) -> None:
        self.set_class(width < 76, "narrow")
        self.set_class(_is_monochrome(self), "monochrome")

    @on(Input.Changed, "#plan-phrase")
    def phrase_changed(self, event: Input.Changed) -> None:
        matched = not self.blocked and event.value.strip() == self.phrase
        self.query_one("#plan-apply", Button).disabled = (
            self.blocked or self.readonly or not matched
        )
        strings = MAINT[self._lang()]
        state_widget = self.query_one("#plan-phrase-state", Static)
        state_widget.update(strings["phrase_unlocked"] if matched else strings["phrase_locked"])
        state_widget.set_class(matched, "unlocked")

    @on(Button.Pressed)
    def choose(self, event: Button.Pressed) -> None:
        if event.button.id in {"plan-cancel", "plan-retry", "plan-apply"}:
            self.dismiss(event.button.id.removeprefix("plan-"))
