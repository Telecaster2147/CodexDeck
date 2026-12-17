import gzip
import io
import tarfile
import tempfile
import unittest
from pathlib import Path

from codexdeck import VERSION
from tools.build_suite import audit, audit_sdist, normalize_sdist, version


class PackagingTests(unittest.TestCase):
    def test_no_runtime_data_in_releases(self):
        for filename in (
            "pkg/docs/releases/v9.8.7.md",
            "pkg/docs/development/testing.md", "pkg/docs/maintainers/runbook.md",
            "pkg/assets/screenshots/overview.png", "pkg/tests/test_cli.py", ".env.local",
            "pkg/.agents/skills/tool.md", "pkg/AGENTS.override.md", "state.sqlite-journal",
            "test/.local/data.py", "lib/AGENTS.md", ".env", "../error", "home/auth.json",
            "state_5.sqlite-wal", "home-wake.json", "private.key", "debug.log",
            "codex-auto/groups.json", "preferences.json", "linked-homes.json",
            "last-maintenance.json", "goal-offsets-v1.json", "quota-recheck.json",
        ):
            with self.subTest(filename=filename), self.assertRaises(ValueError):
                audit({filename})
        audit({"codexdeck/cli.py", "codexdeck_management/panel.tcss"})
        self.assertEqual(version(), VERSION)

    def test_source_archive_normalizes_tar_owners_and_omits_gzip_name(self):
        payload = b"fixture\n"
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "source.tar.gz"
            with (
                source.open("wb") as output,
                gzip.GzipFile(filename="/fixture/source.tar", mode="wb", fileobj=output) as zipped,
                tarfile.open(fileobj=zipped, mode="w") as archive,
            ):
                member = tarfile.TarInfo("source/PKG-INFO")
                member.size = len(payload)
                member.mode = 0o640
                member.uid, member.gid = 1234, 5678
                member.uname, member.gname = "builder", "local-group"
                member.pax_headers = {"uname": "pax-builder", "gid": "9876"}
                archive.addfile(member, io.BytesIO(payload))
            with self.assertRaisesRegex(ValueError, "gzip header"):
                audit_sdist(source)
            tar_bytes = gzip.decompress(source.read_bytes())
            source.write_bytes(gzip.compress(tar_bytes))
            with self.assertRaisesRegex(ValueError, "owner metadata"):
                audit_sdist(source)
            normalize_sdist(source)
            audit_sdist(source)
            with tarfile.open(source) as archive:
                member = archive.getmember("source/PKG-INFO")
                self.assertEqual((member.uid, member.gid, member.uname, member.gname), (0, 0, "", ""))
                self.assertEqual(member.mode, 0o640)
                with archive.extractfile(member) as contents:
                    self.assertEqual(contents.read(), payload)
