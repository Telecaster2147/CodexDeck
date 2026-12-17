"""Release drafts are private local inputs, not public documentation."""

import subprocess
import tempfile
import unittest
from pathlib import Path


class DraftTests(unittest.TestCase):
    def test_preview_needs_both_languages_and_removes_old_links(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            helper = root / "tools/create_draft.sh"
            helper.parent.mkdir()
            helper.write_bytes((Path(__file__).parents[1] / "tools/create_draft.sh").read_bytes())
            config = root / "src/codexdeck/config.py"
            config.parent.mkdir(parents=True)
            config.write_text('__version__ = "9.8.7"\n')
            notes = root / ".local/releases"
            notes.mkdir(parents=True)
            header = "# CodexDeck 9.8.7\n\n[Other](https://example.org/docs/releases/other.md)\n\n"
            (notes / "v9.8.7.md").write_text(header + "更新内容")
            command = ["bash", str(helper), "--preview"]
            self.assertNotEqual(subprocess.run(command, capture_output=True).returncode, 0)
            (notes / "v9.8.7.en.md").write_text(header + "New features")
            body = subprocess.check_output(command, text=True)
            self.assertIn("更新内容", body)
            self.assertIn("New features", body)
            self.assertEqual(body.count("# CodexDeck 9.8.7"), 1)
            self.assertIn("</details>", body)
            self.assertNotIn("/docs/releases/", body)
