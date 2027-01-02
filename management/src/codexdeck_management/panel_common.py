"""Small dialogs shared by the F2 views."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from codexdeck.presentation.tui.theme import state_colors
from codexdeck.utils import operator_text, redact_sensitive
from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.content import Content
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Button, Checkbox, Input, Static

from codex_auto.config_ui import cell_width

CSS_PATH = Path(__file__).with_name("panel.tcss")


@dataclass(frozen=True)
class Choice:
    key: str
    label: str
    variant: str = "default"


@dataclass(frozen=True)
class ToggleOption:
    key: str
    label: str
    description: str = ""
    value: bool = False


def resolve_dialog_colors(widget: Widget) -> dict[str, str]:
    """Return semantic style tokens adapted to the active theme and monochrome mode."""
    try:
        screen = widget.app.default_screen
        mono = screen.has_class("monochrome") or bool(
            getattr(widget.app, "no_color", False)
            or getattr(widget.app, "_strip_color", None) is not None
        )
        if mono:
            return {
                "primary": "bold",
                "success": "",
                "warning": "",
                "error": "",
                "muted": "dim",
                "text": "",
            }
        theme = widget.app.current_theme
        colors = state_colors(theme.dark, theme.name)
        return {
            "primary": colors["info"],
            "success": colors["success"],
            "warning": colors["warning"],
            "error": colors["error"],
            "muted": "dim" if theme.ansi else colors["muted"],
            "text": "" if theme.ansi else colors["text"],
        }
    except Exception:
        return {
            "primary": "cyan",
            "success": "green",
            "warning": "yellow",
            "error": "red",
            "muted": "dim",
            "text": "",
        }


def _sanitize_text_line(line: Text, *, max_cells: int) -> Text:
    """Keep inline spans only when their source offsets are unchanged."""
    raw = line.plain
    cleaned = operator_text(raw, max_cells=max_cells)
    if cleaned == raw:
        return line.copy()
    return Text(cleaned, style=line.style)


def sanitize_rich_text(value: str | Text, *, max_cells: int = 512) -> Text:
    """Return a sanitized Rich Text copy preserving safe inline styling."""
    raw = value if isinstance(value, str) else value.plain
    redacted = redact_sensitive(raw)
    if isinstance(value, str) or raw != redacted:
        safe = "\n".join(
            operator_text(line, max_cells=max_cells) for line in redacted.split("\n")
        )
        return Text(safe, style=value.style if isinstance(value, Text) else "")
    lines = value.split("\n", include_separator=False, allow_blank=True)
    out = Text(style=value.style)
    for index, line in enumerate(lines):
        if index:
            out.append("\n")
        out.append_text(_sanitize_text_line(line, max_cells=max_cells))
    return out


def render_kv_sections(
    sections: Sequence[tuple[str, Sequence[tuple[str, str | Text]]]],
    colors: Mapping[str, str] | None = None,
) -> Text:
    """Format grouped key-value metadata with styled headings and muted labels."""
    palette = colors or {
        "primary": "cyan",
        "success": "green",
        "warning": "yellow",
        "error": "red",
        "muted": "dim",
        "text": "",
    }
    heading_style = f"bold {palette['primary']}" if palette.get("primary") and palette["primary"] != "bold" else "bold"
    muted_style = palette.get("muted") or "dim"
    out = Text()
    for section_index, (heading, rows) in enumerate(sections):
        if section_index:
            out.append("\n\n")
        out.append(heading, style=heading_style)
        key_width = max((cell_width(key) for key, _ in rows if key), default=0)
        for key, value in rows:
            out.append("\n")
            if not key:
                if isinstance(value, Text):
                    out.append_text(value)
                else:
                    out.append(value, style=muted_style)
                continue
            pad = max(0, key_width - cell_width(key))
            out.append(f"{key}{' ' * pad}", style=muted_style)
            out.append(" · ", style="dim")
            if isinstance(value, Text):
                out.append_text(value)
            else:
                out.append(value, style="bold")
    return out


class MarkedCheckbox(Checkbox):
    """Make the checked state readable in terminals with colors disabled."""

    def render(self) -> Content:
        marker = "[x]" if self.value else "[ ]"
        label = self.label.pad(1, 1).stylize_before(self.get_visual_style("toggle--label"))
        return Content.assemble((marker, self.get_visual_style("toggle--button")), label)


class QuotaDialog(ModalScreen):
    CSS_PATH = CSS_PATH
    BINDINGS = [("escape", "cancel", "返回")]

    def __init__(self, *, autofocus: str | None = None) -> None:
        super().__init__(classes="quota-dialog")
        self._initial_focus = autofocus

    def _lang(self) -> str:
        return "en" if getattr(self.app, "language", "zh") == "en" else "zh"

    def _sync_size_class(self) -> None:
        self.set_class(self.size.width < 65 or self.size.height < 26, "narrow")
        try:
            mono = self.app.default_screen.has_class("monochrome") or bool(
                getattr(self.app, "no_color", False)
                or getattr(self.app, "_strip_color", None) is not None
            )
        except Exception:
            mono = False
        self.set_class(mono, "monochrome")

    def on_mount(self) -> None:
        self._sync_size_class()
        if self._initial_focus:
            self.query_one(self._initial_focus).focus()

    def on_resize(self, event: events.Resize) -> None:
        self._sync_size_class()

    def action_cancel(self) -> None:
        self.dismiss(None)


def _dialog_button(
    label: str,
    *,
    id: str,
    variant: str = "default",
    disabled: bool = False,
) -> Button:
    button = Button(label, id=id, variant=variant, disabled=disabled)
    button.styles.line_pad = 0
    return button


class ChoiceDialog(QuotaDialog):
    def __init__(
        self,
        title: str,
        explanation: str | Text,
        choices: tuple[Choice, ...] = (),
        *,
        confirm_name: str | None = None,
        copy_text: str | None = None,
        tone: str = "default",
    ) -> None:
        super().__init__(autofocus="#quota-confirm-input" if confirm_name else ".quota-dialog-body")
        self.title_text = title
        self.explanation = explanation
        self.choices = choices
        self.confirm_name = confirm_name
        self.copy_text = copy_text
        if tone in {"warning", "error"}:
            self.add_class(f"tone-{tone}")

    def _button_labels(self) -> list[str]:
        en = self._lang() == "en"
        back_label = "Back Esc" if en else "返回 Esc"
        copy_label = "Copy" if en else "复制"
        labels = [choice.label for choice in self.choices]
        if self.copy_text:
            labels.append(copy_label)
        labels.append(back_label)
        return labels

    def _available_action_width(self) -> int:
        width = self.size.width
        if width <= 0:
            try:
                width = self.app.size.width
            except Exception:
                width = 80
        if width < 65 or (0 < self.size.height < 26):
            # .quota-dialog.narrow: width 96%, padding 0 1, round border (2)
            return max(20, (width * 96) // 100 - 4)
        # .quota-dialog-card: width 88%, max-width 84, padding 1 2, round border (2)
        return max(20, min((width * 88) // 100, 84) - 6)

    def _sync_actions_layout(self) -> None:
        if not self.is_mounted:
            return
        actions = self.query_one(".quota-dialog-actions", Horizontal)
        labels = self._button_labels()
        narrow = self.has_class("narrow")
        # Textual Button adds 1 cell padding per side inside its label unless compact,
        # plus CSS padding 0 (narrow) or 0 1 (wide), plus margin-right 1 between buttons.
        pad = 2 if narrow else 4
        avail = self._available_action_width()
        total = sum(cell_width(lbl) + pad for lbl in labels) + max(0, len(labels) - 1)
        fits_row = total <= avail
        col_width = (avail - 1) // 2
        fits_grid = (
            not fits_row
            and len(labels) >= 3
            and avail >= 36
            and all(cell_width(lbl) + pad <= col_width for lbl in labels)
        )
        actions.set_class(fits_grid, "grid-actions")
        actions.set_class(not fits_row and not fits_grid, "stack-actions")

    def compose(self) -> ComposeResult:
        en = self._lang() == "en"
        back_label = "Back Esc" if en else "返回 Esc"
        copy_label = "Copy" if en else "复制"
        title = operator_text(redact_sensitive(self.title_text))
        detail = sanitize_rich_text(self.explanation, max_cells=512)
        with Vertical(classes="quota-dialog-card"):
            yield Static(Text(title), classes="quota-dialog-title")
            with VerticalScroll(classes="quota-dialog-body"):
                yield Static(detail, classes="quota-dialog-detail")
            with Vertical(classes="quota-dialog-footer"):
                if self.confirm_name:
                    prompt = f"Type {self.confirm_name}" if en else f"输入 {self.confirm_name}"
                    yield Input(placeholder=prompt, compact=True, id="quota-confirm-input")
                    yield Static("", id="quota-confirm-error")
                with Horizontal(classes="quota-dialog-actions"):
                    for choice in self.choices:
                        yield _dialog_button(
                            choice.label,
                            id=choice.key,
                            variant=choice.variant,
                            disabled=self.confirm_name is not None,
                        )
                    if self.copy_text:
                        yield _dialog_button(copy_label, id="quota-copy")
                    yield _dialog_button(back_label, id="quota-cancel")

    def on_mount(self) -> None:
        super().on_mount()
        self._sync_actions_layout()
        if not self.confirm_name:
            body = self.query_one(".quota-dialog-body", VerticalScroll)
            self.call_after_refresh(body.scroll_home, animate=False)

    def on_resize(self, event: events.Resize) -> None:
        super().on_resize(event)
        self._sync_actions_layout()

    def on_input_changed(self, event: Input.Changed) -> None:
        for choice in self.choices:
            self.query_one(f"#{choice.key}", Button).disabled = event.value != self.confirm_name
        if self.confirm_name:
            self.query_one("#quota-confirm-error", Static).update("")

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if len(self.choices) == 1 and event.value == self.confirm_name:
            self.dismiss(self.choices[0].key)
        elif self.confirm_name and event.value == self.confirm_name and self.choices:
            self.query_one(f"#{self.choices[0].key}", Button).focus()
        elif self.confirm_name and event.value != self.confirm_name:
            en = self._lang() == "en"
            msg = f"Type {self.confirm_name} to confirm" if en else f"请输入 {self.confirm_name} 确认"
            self.query_one("#quota-confirm-error", Static).update(Text(msg))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button = event.button.id
        if button == "quota-copy" and self.copy_text is not None:
            self.app.copy_to_clipboard(self.copy_text)
            self.notify("Copied" if self._lang() == "en" else "已复制")
        else:
            choices = {choice.key for choice in self.choices}
            self.dismiss(button if button in choices else None)


class _SettingCheckbox(MarkedCheckbox):
    """Ignore repeated toggles during a save without moving keyboard focus."""

    saving = False

    def toggle(self):
        return self if self.saving else super().toggle()


class ToggleDialog(QuotaDialog):
    """Settings modal with live MarkedCheckbox toggles that stay open on change."""

    def __init__(
        self,
        title: str,
        explanation: str | Text,
        options: tuple[ToggleOption, ...],
        on_toggle: Callable[[str, bool, Callable[[bool | None, str], None]], None],
    ) -> None:
        autofocus = f"#{options[0].key}" if options else ".quota-dialog-body"
        super().__init__(autofocus=autofocus)
        self.title_text = title
        self.explanation = explanation
        self.options = options
        self._on_toggle = on_toggle

    def compose(self) -> ComposeResult:
        en = self._lang() == "en"
        title = operator_text(redact_sensitive(self.title_text))
        detail = sanitize_rich_text(self.explanation, max_cells=512)
        with Vertical(classes="quota-dialog-card"):
            yield Static(Text(title), classes="quota-dialog-title")
            with VerticalScroll(classes="quota-dialog-body"):
                if detail.plain:
                    yield Static(detail, classes="quota-dialog-detail")
                for option in self.options:
                    yield _SettingCheckbox(
                        operator_text(redact_sensitive(option.label)),
                        value=option.value,
                        id=option.key,
                    )
                    if option.description:
                        desc = operator_text(redact_sensitive(option.description))
                        yield Static(Text(desc, style="dim"), classes="quota-toggle-desc")
            with Vertical(classes="quota-dialog-footer"):
                yield Static("", id="quota-toggle-status")
                with Horizontal(classes="quota-dialog-actions"):
                    yield _dialog_button("Back Esc" if en else "返回 Esc", id="quota-cancel")

    def on_mount(self) -> None:
        super().on_mount()
        body = self.query_one(".quota-dialog-body", VerticalScroll)
        self.call_after_refresh(body.scroll_home, animate=False)

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        option_id = event.checkbox.id
        if not option_id:
            return
        checkbox = event.checkbox
        requested = event.value
        checkbox.saving = True
        saving = "Saving…" if self._lang() == "en" else "正在保存…"
        self.query_one("#quota-toggle-status", Static).update(saving)

        def applied(actual: bool | None, status: str) -> None:
            if not self.is_mounted:
                return
            checkbox.saving = False
            saved = actual is not None
            value = actual if saved else not requested
            if checkbox.value != value:
                with checkbox.prevent(Checkbox.Changed):
                    checkbox.value = value
            colors = resolve_dialog_colors(self)
            safe_status = operator_text(redact_sensitive(status))
            style = colors["success" if saved else "warning"] or "bold"
            msg = Text(("✓ " if saved else "! ") + safe_status, style=style)
            self.query_one("#quota-toggle-status", Static).update(msg)

        self._on_toggle(option_id, requested, applied)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "quota-cancel":
            self.dismiss(None)
