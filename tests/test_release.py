"""Release gates prepare a complete draft and reject unsafe retries."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class ReleaseTests(unittest.TestCase):
    def run_fixture(self, *, published: bool = False, stale_tag: bool = False,
                    auth_failure: bool = False, draft: bool = False, wrong_sha: bool = False,
                    incomplete: bool = False) -> tuple[int, str]:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "tools").mkdir()
            (root / "src/codexdeck").mkdir(parents=True)
            (root / "src/codexdeck/config.py").write_text('__version__ = "9.8.7"\n')
            shutil.copy(ROOT / "tools/release.sh", root / "tools/release.sh")
            binary = root / "bin"
            binary.mkdir()
            git = binary / "git"
            git.write_text(
                '#!/bin/sh\nif [ "$1" = rev-parse ]; then echo fixture-sha; '
                'elif [ "$STALE_TAG" = 1 ]; then printf "old-sha\\trefs/tags/v9.8.7\\n"; fi\n'
            )
            gh = binary / "gh"
            gh.write_text(
                '#!/bin/sh\n[ "$AUTH_FAILURE" = 1 ] && exit 1\n'
                'case "$1 $2" in\n'
                '"api --paginate") echo "$RELEASES";;\n'
                '"api --method") echo tag;;\n'
                '"release upload")\n'
                '  shift 3; echo upload\n'
                '  while [ "$1" != --repo ]; do basename "$1"; shift; done > uploaded\n'
                '  if [ "$INCOMPLETE" = 1 ]; then sed -i "1d" uploaded; fi;;\n'
                '"release view") jq -Rn '
                '\'{isDraft: true, url: "draft-url", assets: [inputs | {name: ., state: "uploaded"}]}\' '
                '< uploaded;;\n'
                '*) exit 1;;\nesac\n'
            )
            uv = binary / "uv"
            uv.write_text(
                '#!/bin/sh\n[ "$4" = build ] || exit 0\n'
                'cd "$8" || exit 1\n'
                'for package in codexdeck codexdeck_management; do\n'
                '  wheel="$package-9.8.7-py3-none-any.whl"\n'
                '  echo wheel > "$wheel"\n'
                '  echo source > "$package-9.8.7.tar.gz"\n'
                '  sha256sum "$wheel" > "$wheel.sha256"\n'
                'done\n'
            )
            for command in (git, gh, uv):
                command.chmod(0o755)
            releases = [{
                "tag_name": "v9.8.7", "draft": not published, "id": 123,
                "target_commitish": "other-sha" if wrong_sha else "fixture-sha",
                "body": "Reviewed notes",
            }] if published or stale_tag or draft else []
            result = subprocess.run(
                ["bash", str(root / "tools/release.sh")],
                env={**os.environ, "PATH": f"{binary}:{os.environ['PATH']}",
                     "GITHUB_REPOSITORY": "owner/project", "GITHUB_SHA": "fixture-sha",
                     "RELEASES": json.dumps(releases), "STALE_TAG": str(int(stale_tag)),
                     "AUTH_FAILURE": str(int(auth_failure)), "INCOMPLETE": str(int(incomplete))},
                text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False,
            )
            return result.returncode, result.stdout

    def test_published_version_skips_build_and_missing_notes(self) -> None:
        code, output = self.run_fixture(published=True)
        self.assertEqual(code, 0, output)
        self.assertIn("already published", output)

    def test_missing_notes_stops_release(self) -> None:
        code, _ = self.run_fixture()
        self.assertNotEqual(code, 0)

    def test_draft_for_other_commit_stops_before_upload(self) -> None:
        code, output = self.run_fixture(draft=True, wrong_sha=True)
        self.assertNotEqual(code, 0)
        self.assertNotIn("upload", output)

    def test_existing_tag_on_other_commit_stops_release(self) -> None:
        code, _ = self.run_fixture(stale_tag=True)
        self.assertNotEqual(code, 0)

    def test_auth_error_is_not_mistaken_for_missing_release(self) -> None:
        code, _ = self.run_fixture(auth_failure=True)
        self.assertNotEqual(code, 0)

    def test_complete_draft_stays_private(self) -> None:
        code, output = self.run_fixture(draft=True)
        self.assertEqual(code, 0, output)
        self.assertEqual(output.splitlines()[-2:], ["upload", "draft-url"])

    def test_missing_uploaded_asset_fails_draft(self) -> None:
        code, output = self.run_fixture(draft=True, incomplete=True)
        self.assertNotEqual(code, 0, output)
        self.assertIn("upload", output)
        self.assertNotIn("draft-url", output)

    def test_release_requires_manual_dispatch_and_successful_ci_for_commit(self) -> None:
        ci = (ROOT / ".github/workflows/ci.yml").read_text()
        self.assertNotIn("uses: ./.github/workflows/release.yml", ci)
        release = (ROOT / ".github/workflows/release.yml").read_text()
        self.assertIn("ref: ${{ github.sha }}", release)
        self.assertIn("cancel-in-progress: false", release)
        self.assertIn("github.ref == 'refs/heads/main'", release)
        self.assertIn("workflow_dispatch:", release)
        self.assertNotIn("workflow_call:", release)
        self.assertIn('--event push --branch main --commit "$GITHUB_SHA"', release)
        self.assertIn('.headSha == $sha and .status == "completed"', release)
        self.assertIn('length == 1 and .[0].conclusion == "success"', release)
        self.assertNotIn("pull_request_target", release)
