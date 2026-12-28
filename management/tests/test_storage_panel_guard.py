from types import SimpleNamespace
from unittest.mock import Mock

from codexdeck_management.storage_panel import StoragePanel


def test_unavailable_log_never_opens_confirmation():
    for row in (None, {"status": "busy"}, {"status": "changed"}, {"status": "unknown"}):
        panel = SimpleNamespace(app=Mock(), selected=lambda: row)
        StoragePanel.review(panel)
        panel.app.push_screen.assert_not_called()
