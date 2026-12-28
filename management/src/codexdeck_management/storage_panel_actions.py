"""Storage scans use the F4 task owner so page cancellation remains scoped."""

from .panel_common import Choice, ChoiceDialog
from .tasks import submit
from .views.storage import home, prompt, size


class StorageActions:
    def scan(self) -> None:
        from . import storage_report

        if self.state in {"scan", "write"}:
            return

        def work(task):
            try:
                return storage_report.analyze(stop=task.stop)
            except InterruptedError:
                return None

        def ready(data):
            self.report = data
            self.update_state("cancel" if data is None else "ready" if data["logs"] else "empty")

        if submit(self.parent, "Storage" if self.en else "存储分析", work, ready,
                  lane="read", cancellable=True, failed=lambda _: self.update_state("failed")):
            self.report = None
            self.update_state("scan")
        else:
            self.update_state("busy")

    def review(self) -> None:
        row = self.selected()
        if not row or row["status"] != "ready":
            return
        title = "Compact log database?" if self.en else "确认压缩日志库？"
        choice = Choice("storage-confirm", "Compact" if self.en else "确认压缩", "warning")
        dialog = ChoiceDialog(title, prompt(row, self.en), (choice,), tone="warning")

        def chosen(answer):
            if answer == choice.key and self.selected() is row:
                self._execute(row["home"], row["token"])

        self.app.push_screen(dialog, chosen)

    def _execute(self, name: str, token: str) -> None:
        from . import storage_report

        def work(task):
            return storage_report.execute(name, token)

        def done(result):
            self.update_state("done", f"{size(result['saved'])} · {home(name)}")

        def failed(code):
            self.update_state("blocked", storage_report.reason(code, self.en))

        if submit(self.parent, "Compact logs" if self.en else "压缩日志库", work, done,
                  failed=failed):
            self.report = None
            self.update_state("write")
        else:
            self.update_state("busy")
