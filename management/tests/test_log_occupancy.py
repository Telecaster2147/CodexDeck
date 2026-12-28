import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from codexdeck_management.session.log_occupancy import busy_logs


class LogOccupancyTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.a, self.b, self.c = self.homes = [root / k for k in (".codex", "b", "c")]
        for home in self.homes:
            home.mkdir()
        self.proc = root / "proc"
        self.pid = self.proc / "123"
        self.fd = self.pid / "fd"
        self.fd.mkdir(parents=True)
        (self.pid / "status").write_text(f"Uid:\t{os.getuid()}\nState:\tS")
        (self.pid / "comm").write_text("codex\n")
        (self.pid / "cwd").symlink_to(root)
        self.env = self.pid / "environ"
        self.env.write_bytes(f"HOME={root}\0".encode())

    def scan(self):
        return busy_logs(self.homes, self.proc)

    def test_relative_and_alias(self):
        (self.b.parent / "alias").symlink_to(self.a)
        self.env.write_bytes(b"CODEX_HOME=alias\0CODEX_SQLITE_HOME=b\0")
        self.assertEqual(self.scan(), {self.a: "active", self.b: "active"})
        (self.pid / "cwd").unlink()
        self.assertEqual(self.scan(), dict.fromkeys(self.homes, "unverified"))

    def test_daemon_and_unverified(self):
        (self.pid / "comm").write_text("worker")
        (self.pid / "cmdline").write_bytes(b"/bin/codex\0app-server\0")
        self.assertEqual(self.scan(), {self.a: "active"})
        self.env.unlink()
        db = self.c / "logs_2.sqlite"
        db.touch()
        (self.fd / "5").symlink_to(db)
        self.assertEqual(self.scan(), {self.a: "unverified", self.b: "unverified", self.c: "active"})
        (self.fd / "5").unlink()
        self.fd.rmdir()
        (self.pid / "cmdline").write_bytes(b"/bin/editor\0")
        self.assertEqual(self.scan(), {})
        self.assertEqual(busy_logs(self.homes, self.proc / "missing"),
                         dict.fromkeys(self.homes, "unverified"))

    def test_external_readers(self):
        (self.pid / "comm").write_text("sqlite3")
        for suffix in ("", "-shm", "-wal", "-journal"):
            path = self.a / ("logs_2.sqlite" + suffix)
            path.touch()
            link = self.fd / "8"
            link.hardlink_to(path)
            self.assertEqual(self.scan(), {self.a: "active"})
            path.unlink()
            path.touch()
            self.assertEqual(self.scan(), {})
            link.unlink()
        (self.fd / "9").symlink_to(path)
        (self.pid / "status").write_text(f"Uid:\t{os.getuid() + 1}")
        self.assertEqual(self.scan(), {})
        (self.pid / "status").write_text(f"Uid:\t{os.getuid()}\nState:\tZ")
        self.assertEqual(self.scan(), {})
