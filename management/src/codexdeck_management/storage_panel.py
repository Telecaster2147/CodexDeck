"""An on-demand, independent F4 storage subpage."""

from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Button, OptionList, Static

from .storage_panel_actions import StorageActions
from .views.storage import MESSAGES, breakdown, home, overview, size


class StoragePanel(StorageActions, Vertical):
    state = "idle"
    detail = ""
    report = None
    en = False

    def compose(self) -> ComposeResult:
        with Horizontal(id="storage-controls"):
            yield Button(id="storage-scan", compact=True)
            yield Button(id="storage-review", compact=True)
        yield Static(id="storage-status", markup=False)
        yield Static(id="storage-total")
        with Vertical(id="storage-body"):
            with VerticalScroll(id="storage-usage"):
                yield Static(id="storage-breakdown")
            with Vertical(id="storage-logs"):
                yield Static(id="storage-title")
                yield OptionList(id="storage-options")

    def on_resize(self, event: events.Resize) -> None:
        self.set_class(event.size.width >= 96, "wide")

    def update_state(self, state: str, detail: str = "") -> None:
        # Starting a task hides both the breakdown and the log list. Keep
        # shortcuts routed through F4 even when the task finishes off-screen.
        if state in {"scan", "write"} and self.has_focus_within:
            self.screen.set_focus(self.query_one("#storage-scan"))
        self.state, self.detail = state, detail
        self.apply_language("en" if self.en else "zh")

    def apply_language(self, lang: str) -> None:
        en = self.en = lang == "en"
        self.query_one("#storage-scan", Button).label = "Scan (r)" if en else "分析 (r)"
        self.query_one("#storage-review", Button).label = "Review compaction" if en else "预览压缩"
        self.query_one("#storage-review").disabled = True
        self.query_one("#storage-status", Static).update(
            f"{MESSAGES[self.state][en]} {self.detail}"
        )
        self.query_one("#storage-body").display = self.report is not None
        self.query_one("#storage-total").display = self.report is not None
        options = self.query_one(OptionList)
        index = options.highlighted or 0
        options.clear_options()
        if self.report is None:
            return
        from . import storage_report

        self.query_one("#storage-total", Static).update(overview(self.report, en))
        self.query_one("#storage-breakdown", Static).update(breakdown(self.report, en))
        self.query_one("#storage-title", Static).update(
            "Log DB · Size · Est. savings / status" if en else "日志库 · 大小 · 预计回收 / 状态"
        )
        for row in self.report["logs"]:
            label = Text(home(row["home"]), style="bold")
            label.append(f" · {size(row['bytes'])} · ", "dim")
            label.append(size(row["estimated_reclaim"]) if row["status"] == "ready"
                         else storage_report.reason(row["status"], en))
            options.add_option(label)
        if options.option_count:
            options.highlighted = min(index, options.option_count - 1)
            self.highlight()

    def selected(self):
        index = self.query_one(OptionList).highlighted
        if self.report and index is not None and index < len(self.report["logs"]):
            return self.report["logs"][index]
        return None

    @on(OptionList.OptionHighlighted)
    def highlight(self) -> None:
        row = self.selected()
        self.query_one("#storage-review").disabled = not row or row["status"] != "ready"

    @on(Button.Pressed)
    def press(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "storage-scan":
            self.scan()
        elif event.button.id == "storage-review":
            self.review()

    @on(OptionList.OptionSelected)
    def open_log(self) -> None:
        self.review()
