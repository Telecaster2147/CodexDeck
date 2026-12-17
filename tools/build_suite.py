"""Build both distributions from the current checkout and audit the public archives."""

from __future__ import annotations

import argparse
import ast
import gzip
import hashlib
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
OWNER_FIELDS = ("uid", "gid", "uname", "gname")


def version() -> str:
    for node in ast.parse((ROOT / "src/codexdeck/config.py").read_text()).body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "__version__" for target in node.targets
        ):
            return str(ast.literal_eval(node.value))
    raise ValueError("missing CodexDeck version")


def audit(names: set[str]) -> None:
    for name in names:
        path = PurePosixPath(name)
        if (
            path.is_absolute()
            or set(path.parts).intersection({
                "tests", ".agents", ".claude", ".codex", ".multicodex", "AGENTS.override.md",
                "CLAUDE.md", "development", "maintainers", "screenshots", "drafts", "reports",
                "internal", "releases", "notes", ".planning", ".planning-with-skills", ".aws",
                "..", ".env", ".git", ".local", ".venv",
                "__pycache__", ".pytest_cache", "AGENTS.md", "auth.json", "settings.json",
                "groups.json", "preferences.json", "linked-homes.json", "quota-recheck.json",
                "last-maintenance.json", "goal-offsets-v1.json",
                "home-rotation.json", "home-rotation.lock", "home-wake.json", "home-wake.lock",
                "quota-query.json", "deck-tasks.json", "deck-tasks.jsonl",
                "deck-task.lock", "mutation.lock", "session_index.jsonl", "history.jsonl",
                ".codex-auto",
            })
            or path.name.startswith((".env.", "rollout-"))
            or re.search(r"\.(?:sqlite(?:-wal|-shm|-journal)?|log|pem|pyc|key|sock)$", name)
        ):
            raise ValueError(f"private or generated file in archive: {name}")


def normalize_sdist(path: Path) -> None:
    with tempfile.TemporaryDirectory(dir=path.parent) as temporary:
        replacement = Path(temporary) / path.name
        with (
            tarfile.open(path, "r:gz") as source,
            replacement.open("wb") as output,
            gzip.GzipFile(filename="", mode="wb", fileobj=output, mtime=0) as compressed,
            tarfile.open(fileobj=compressed, mode="w") as archive,
        ):
            for member in source:
                member.uid = member.gid = 0
                member.uname = member.gname = ""
                for field in OWNER_FIELDS:
                    member.pax_headers.pop(field, None)
                if member.isfile():
                    with source.extractfile(member) as contents:
                        archive.addfile(member, contents)
                else:
                    archive.addfile(member)
        replacement.replace(path)


def audit_sdist(path: Path) -> None:
    with path.open("rb") as source:
        header = source.read(10)
    # Optional extra data, filename and comment fields can carry local metadata.
    if len(header) != 10 or header[:3] != b"\x1f\x8b\x08" or header[3] & 0x1C:
        raise ValueError(f"unexpected gzip header in {path.name}")
    with tarfile.open(path, "r:gz") as archive:
        audit(set(archive.getnames()))
        for member in archive.getmembers():
            if (member.uid or member.gid or member.uname or member.gname
                    or any(field in member.pax_headers for field in OWNER_FIELDS)):
                raise ValueError(f"owner metadata in source archive: {member.name}")


def check_dist(directory: Path) -> None:
    for package in ("codexdeck", "codexdeck_management"):
        stem = f"{package}-{version()}"
        wheel = directory / f"{stem}-py3-none-any.whl"
        with ZipFile(wheel) as archive:
            names = set(archive.namelist())
            audit(names)
            expected = {"codexdeck/presentation/tui/codexdeck.tcss"}
            roots = {package}
            if package == "codexdeck_management":
                roots.add("codex_auto")
                expected = {f"{package}/{name}.tcss" for name in ("panel", "maintenance", "dashboard")}
                expected.update({"codex_auto/runner.py", f"{package}/sessions.py", f"{package}/clean.py"})
                metadata = archive.read(f"{stem}.dist-info/METADATA").decode()
                if f"Requires-Dist: codexdeck=={version()}" not in metadata.replace(" (", ""):
                    raise ValueError("management must pin the matching monitor")
            roots.add(f"{stem}.dist-info")
            if expected - names or any(name.split("/")[0] not in roots for name in names):
                raise ValueError(f"invalid wheel layout for {package}: {expected - names}")
        audit_sdist(directory / f"{stem}.tar.gz")
        wheel.with_name(wheel.name + ".sha256").write_text(
            f"{hashlib.sha256(wheel.read_bytes()).hexdigest()}  {wheel.name}\n"
        )
        print(f"Verified {stem} wheel and source distribution")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist")
    parser.add_argument("--check-only", action="store_true")
    parser.add_argument("--no-isolation", action="store_true")
    args = parser.parse_args()
    if not args.check_only:
        for package, name in ((ROOT, "codexdeck"), (ROOT / "management", "codexdeck_management")):
            subprocess.run(
                [sys.executable, "-m", "build", *(["--no-isolation"] if args.no_isolation else []),
                 "--outdir", str(args.output.resolve()), str(package)], check=True,
            )
            normalize_sdist(args.output / f"{name}-{version()}.tar.gz")
    check_dist(args.output)


if __name__ == "__main__":
    main()
