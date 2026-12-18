import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from codexdeck.codex.task_reader import LatestTaskReader, _latest_task_in_records
from codexdeck.config import MAX_SESSION_TAIL


def message(text: str) -> bytes:
    payload = {"type": "message", "role": "user", "content": text}
    return (json.dumps({"type": "response_item", "payload": payload}) + "\n").encode()


class LatestTaskReaderTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "rollout.jsonl"
        self.reader = LatestTaskReader()

    def append(self, data: bytes) -> None:
        with self.path.open("ab") as handle:
            handle.write(data)

    def test_large_append_describes_only_complete_meaningful_input(self):
        self.path.write_bytes(b"{}\n" * (MAX_SESSION_TAIL // 3) + message("first task"))
        self.assertEqual(self.reader.read(self.path), "first task")
        self.append(b"{}\n")
        with patch("codexdeck.codex.task_reader._latest_task_in_records",
                   wraps=_latest_task_in_records) as parse:
            self.assertEqual(self.reader.read(self.path), "first task")
            parse.assert_called_once_with(b"{}")
        self.append(message("second task")[:-1])
        self.assertEqual(self.reader.read(self.path), "first task")
        self.append(b"\n" + message("# AGENTS.md\nignore"))
        self.assertEqual(self.reader.read(self.path), "second task")

    def test_invalidated_stream_resets_cached_task(self):
        self.path.write_bytes(message("old"))
        self.assertEqual(self.reader.read(self.path), "old")
        self.path.write_bytes(b"{}\n" * 100)
        self.assertEqual(self.reader.read(self.path), "")
        replacement = self.path.with_suffix(".new")
        replacement.write_bytes(message("replacement"))
        replacement.replace(self.path)
        self.assertEqual(self.reader.read(self.path), "replacement")

    def test_oversize_record_skips_its_continuation(self):
        self.path.write_bytes(b"x" * (MAX_SESSION_TAIL + 1))
        self.assertEqual(self.reader.read(self.path), "")
        self.append(message("embedded false message") + message("real message"))
        self.assertEqual(self.reader.read(self.path), "real message")
