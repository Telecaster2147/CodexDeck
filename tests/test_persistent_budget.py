import json
import tempfile
import unittest
from pathlib import Path

from codexdeck.presentation.tui.persistent_budget import budget_label


class PersistentBudgetTests(unittest.TestCase):
    def test_only_report_explicit_catalog_limits(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            path = home / "models_cache.json"
            self.assertEqual(budget_label(home, "example", "zh"), "")
            data = {"models": [{"slug": "example",
                                "persistent_turn_budget": {"budget_seconds": 123},
                                "persistent_cost_budget": {"initial_budget": 55}}]}
            path.write_text(json.dumps(data))
            self.assertEqual(budget_label(home, "other", "en"), "")
            self.assertIn("123s / 55 units", budget_label(home, "example", "en"))
            self.assertIn("模型目录预算", budget_label(home, "example", "zh"))
            path.write_text("{}")
            self.assertEqual(budget_label(home, "example", "en"), "")
