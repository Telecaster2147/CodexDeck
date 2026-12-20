"""Keep upstream release checks isolated from the publishing workflow."""

import unittest
from pathlib import Path


class NativeWorkflowTests(unittest.TestCase):
    def test_release_tracking_is_read_only_and_verifies_native_asset(self):
        root = Path(__file__).resolve().parents[1]
        workflow = (root / ".github/workflows/native-compatibility.yml").read_text()
        self.assertIn("schedule:", workflow)
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("release: [latest,", workflow)
        self.assertIn("contents: read", workflow)
        self.assertNotIn(": write", workflow)
        self.assertIn("persist-credentials: false", workflow)
        self.assertIn("repos/openai/codex/releases/", workflow)
        self.assertLess(workflow.index("sha256sum --check"), workflow.index("tar -xOzf"))
        self.assertLess(workflow.index("tar -xOzf"), workflow.index('"$CODEXDECK_TEST_TUI" --version'))
        for suite in ("test_live_index_native.py", "test_tab_rotation.py"):
            self.assertIn(f"management/tests/{suite}", workflow)
            self.assertIn("CODEXDECK_TEST_TUI", (root / "management/tests" / suite).read_text())
