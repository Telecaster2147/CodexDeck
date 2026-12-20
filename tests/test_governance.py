from __future__ import annotations

import ast
import json
import re
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path

from codexdeck import VERSION
from codexdeck.codex.compatibility import (
    COMPATIBILITY_HANDLERS,
    SUPPORTED_CODEX_RELEASES,
    VALIDATED_CODEX_RELEASES,
    compatibility_stats,
)
from codexdeck.codex.events import normalize_log
from codexdeck.codex.replay import ProtocolReplayRunner
from codexdeck.codex.state_store import StateStore
from codexdeck.engine_state import ENGINE_STATE_OWNERS, engine_state_fields
from codexdeck.models import CodexPaths

PROJECT_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = PROJECT_ROOT / "tests" / "fixtures"


class CompatibilityBudgetTests(unittest.TestCase):
    def test_manifest_matches_production_registry_and_every_handler_has_fixture(self) -> None:
        manifest = json.loads((FIXTURES / "compatibility_manifest.json").read_text())
        by_id = {item["handler_id"]: item for item in manifest["handlers"]}

        self.assertEqual(manifest["schema_version"], 2)
        self.assertEqual(
            tuple(item["minor"] for item in manifest["supported_releases"]),
            SUPPORTED_CODEX_RELEASES,
        )
        self.assertEqual(tuple(item["channel"] for item in manifest["supported_releases"]), ("previous", "current"))
        for declared, release in zip(
            manifest["supported_releases"], VALIDATED_CODEX_RELEASES, strict=True
        ):
            self.assertEqual(tuple(declared["observed_versions"]), release.observed_versions)
            self.assertEqual(declared["last_observed_on"], release.last_observed_on)
            self.assertEqual(tuple(declared["semantic_scope"]), release.semantic_scope)
            self.assertEqual(declared["deletion_condition"], release.deletion_condition)
        self.assertEqual(set(by_id), {handler.handler_id for handler in COMPATIBILITY_HANDLERS})
        for handler in COMPATIBILITY_HANDLERS:
            with self.subTest(handler=handler.handler_id):
                self.assertTrue((FIXTURES / handler.fixture).is_file())
                self.assertEqual(by_id[handler.handler_id]["source"], handler.source)
                self.assertEqual(by_id[handler.handler_id]["fixture"], handler.fixture)
                self.assertEqual(
                    by_id[handler.handler_id]["last_observed_version"],
                    handler.last_observed_version,
                )
                self.assertEqual(
                    by_id[handler.handler_id]["last_observed_on"],
                    handler.last_observed_on,
                )
                self.assertNotIn("unversioned", handler.last_observed_version)
                self.assertEqual(by_id[handler.handler_id]["diagnostic_only"], handler.diagnostic_only)
                self.assertTrue(handler.deletion_condition)

    def test_diagnostic_only_handlers_do_not_claim_authoritative_state(self) -> None:
        for handler in COMPATIBILITY_HANDLERS:
            if not handler.diagnostic_only:
                continue
            with self.subTest(handler=handler.handler_id):
                self.assertNotIn(handler.semantics, {"lifecycle", "attention", "terminal ownership"})

    def test_compatibility_stats_are_bounded_maintenance_signals(self) -> None:
        stats = compatibility_stats()
        self.assertEqual(stats["handler_count"], len(COMPATIBILITY_HANDLERS))
        self.assertLessEqual(stats["diagnostic_only_count"], stats["handler_count"])
        self.assertLessEqual(stats["long_unobserved_count"], stats["handler_count"])
        self.assertEqual(stats["supported_release_count"], 2)

    def test_release_fixtures_use_production_replay_and_sqlite_readers(self) -> None:
        manifest = json.loads((FIXTURES / "compatibility_manifest.json").read_text())
        runner = ProtocolReplayRunner()

        for release in manifest["supported_releases"] + manifest["historical_releases"]:
            with self.subTest(release=release["minor"]):
                rollout = FIXTURES / release["rollout"]
                summary = runner.replay_file(rollout, chunk_sizes=(17, 31, 73))
                self.assertEqual(summary.lifecycle, release["expected_lifecycle"])
                self.assertEqual(summary.unknown_events, ())
                terminal, = summary.terminal_sessions
                self.assertEqual(terminal.status, "completed")
                self.assertGreater(terminal.retained_bytes, 0)

                schema = json.loads((FIXTURES / release["sqlite"]).read_text())
                log = json.loads((FIXTURES / release["logs"]).read_text().splitlines()[0])
                self.assertIn(schema["observed_version"], release["observed_versions"])
                with tempfile.TemporaryDirectory() as temporary:
                    root = Path(temporary)
                    state_path = root / "state_5.sqlite"
                    log_path = root / "logs_2.sqlite"
                    create_fixture_table(state_path, schema["state"], {
                        "id": "SESSION_ID",
                        "rollout_path": str(rollout),
                        "cwd": "/workspace-a",
                        "title": "Compatibility fixture",
                        "model": "gpt-test",
                        "reasoning_effort": "high",
                        "preview": "preview",
                        "first_user_message": "request",
                        "cli_version": schema["observed_version"],
                        "history_mode": "paginated",
                    })
                    create_fixture_table(log_path, schema["logs"], {
                        "id": log["id"],
                        "ts": int(log["timestamp"]),
                        "ts_nanos": 0,
                        "level": log["level"],
                        "target": log["target"],
                        "thread_id": log["thread_id"],
                        "process_uuid": log["process_uuid"],
                        "message": log["body"],
                        "feedback_log_body": log["body"],
                    })
                    paths = CodexPaths(
                        root,
                        root,
                        state_path,
                        log_path,
                        root / "session_index.jsonl",
                        root / "sessions",
                    )
                    store = StateStore(paths)
                    try:
                        thread = store.threads(["SESSION_ID"])["SESSION_ID"]
                        self.assertEqual(thread.rollout_path, str(rollout))
                        self.assertEqual(thread.model, "gpt-test")
                        self.assertEqual(store.active_threads([42]), {42: "SESSION_ID"})
                        record, = store.logs_since([42], 0, 0)
                        self.assertEqual(record.body, log["body"])
                        self.assertEqual(
                            [event.kind for event in normalize_log(record)],
                            [release["expected_log_event"]],
                        )
                    finally:
                        store.close()


def create_fixture_table(path: Path, schema: dict, row: dict) -> None:
    names = schema["columns"]
    declarations = {"id": "INTEGER", "ts": "INTEGER", "ts_nanos": "INTEGER"}
    if schema["table"] == "threads":
        declarations = {}
    columns = ", ".join(f"{name} {declarations.get(name, 'TEXT')}" for name in names)
    placeholders = ", ".join("?" for _ in names)
    with sqlite3.connect(path) as connection:
        connection.execute(f"CREATE TABLE {schema['table']} ({columns})")
        connection.execute(
            f"INSERT INTO {schema['table']} VALUES ({placeholders})",
            [row[name] for name in names],
        )


class StaticQualityBudgetTests(unittest.TestCase):
    def test_private_release_drafts_are_ignored_and_public_guides_are_not(self) -> None:
        private_paths = (
            "management/AGENTS.md", "src/AGENTS.override.md", ".claude/settings.json", "CLAUDE.md",
            "docs/internal/notes.md", "reports/analysis.md", ".venv-deck/bin/python",
            "sessions/rollout-sample.jsonl", "rollout-root.jsonl", "session_index.jsonl", "history.jsonl",
            "state/codex-sessions/mutation.lock", "state_5.sqlite-journal", "daemon.sock", "debug.log",
            "uv.whl.sha256", "AGENTS.md", ".env", ".env.local", "private.pem", "secret.key",
            "home/auth.json", ".local/notes.md", ".planning-with-skills/progress.md",
            "config/codex-auto/groups.json", "config/codex-auto/settings.json",
            "state/codex-auto/home-rotation.json", "state/codex-auto/home-wake.lock",
            "config/codexdeck/preferences.json", "state/codexdeck/deck-tasks.jsonl",
            "config/codex-auto/config-sync.json", "state/codex-auto/config-sync-baseline.json",
            "state/codex-auto/config-sync.lock", "state/codex-auto/settings.lock",
            "state/codex-auto/deck-tasks.json", "state/codex-auto/deck-task.lock",
            "state/codex-auto/deck-read-1.lock", "state/codex-auto/deck-audit.lock",
            "state/codex-auto/deck-quota.lock", "state/codex-auto/deck-config.lock",
            "home/.codex-auto-install-scan.json", "home/.codex-sessions-delete.json",
            "config-sync.json", "config-sync-baseline.json", "config-sync.lock", "deck-read-2.lock",
            "archived_sessions/rollout-test.jsonl", "settings.json", "groups.json",
            "config.toml", "models_cache.json", "state/codex-auto/codex-auto.log.lock",
            "state/codex-auto/home-rotation.lock", "bin/.codex-auto/mixed-groups.json",
            "state/codex-sessions/linked-homes.json",
            "cache/codex-sessions/goal-offsets-v1.json", "state/codex-sessions/last-maintenance.json",
            ".aws/credentials", "docs/releases/v9.8.7.md", ".local/releases/v9.8.7.en.md",
        )
        for name in private_paths:
            with self.subTest(path=name):
                result = subprocess.run(
                    ["git", "check-ignore", "--no-index", "-q", name], cwd=PROJECT_ROOT,
                    check=False,
                )
                self.assertEqual(result.returncode, 0)
        for name in (
            "tools/create_draft.sh", "tests/fixtures/rollout-sample.jsonl",
            "management/tests/fixtures/rollout-sample.jsonl", "tests/fixtures/session_index.jsonl",
            "tests/fixtures/history.jsonl", "tests/fixtures/home-rotation.json",
            "tests/fixtures/settings.json", "tests/fixtures/groups.json", "tests/fixtures/config.toml",
            "tests/fixtures/quota-query.json", "tests/fixtures/config-sync.json", "tests/fixtures/deck-tasks.json",
            "tests/fixtures/archived_sessions/example.jsonl", "tests/fixtures/config-sync.lock",
            "uv.lock", "management/MANIFEST.in", "management/LICENSE",
            "tests/fixtures/replay_unknown_phase.jsonl", "src/codexdeck/codex/rollout.py",
            "docs/guide.en.md", "docs/cli-reference.md", "docs/reference/evidence-model.en.md",
            "README.md", "CHANGELOG.md", "CONTRIBUTING.md",
            "tools/release.sh", "tests/fixtures/replay_manifest.json", ".env.example",
        ):
            with self.subTest(path=name):
                result = subprocess.run(
                    ["git", "check-ignore", "--no-index", "-q", name], cwd=PROJECT_ROOT,
                    check=False,
                )
                self.assertEqual(result.returncode, 1)

    def test_bilingual_examples_match_and_link_to_the_other_language(self) -> None:
        docs_root = PROJECT_ROOT / "docs"
        guide_bases = [
            "README",
            "docs/getting-started",
            "docs/guide",
            "docs/homes-and-rotation",
            "docs/sessions-and-maintenance",
            "docs/cli-reference",
        ]
        reference_bases = sorted(
            f"docs/reference/{path.stem}"
            for path in (docs_root / "reference").glob("*.md")
            if not path.name.endswith(".en.md")
        )
        all_pairs = [*guide_bases, *reference_bases]
        for path in [*docs_root.glob("*.md"), *(docs_root / "reference").glob("*.md")]:
            if path.name == "README.md":
                continue
            counterpart = (
                path.with_name(path.name.removesuffix(".en.md") + ".md")
                if path.name.endswith(".en.md")
                else path.with_suffix(".en.md")
            )
            with self.subTest(file=path.relative_to(PROJECT_ROOT).as_posix()):
                self.assertTrue(counterpart.is_file())

        blocks = re.compile(r"^```bash\n(.*?)^```$", re.MULTILINE | re.DOTALL)
        for base in all_pairs:
            zh = (PROJECT_ROOT / f"{base}.md").read_text()
            en = (PROJECT_ROOT / f"{base}.en.md").read_text()
            with self.subTest(document=base):
                target = Path(base).name
                self.assertIn(f"]({target}.en.md)", zh)
                self.assertIn(f"]({target}.md)", en)
                examples = blocks.findall(zh)
                if base in guide_bases:
                    self.assertTrue(examples)
                self.assertEqual(examples, blocks.findall(en))

    def test_readme_links_to_user_guides_and_public_references(self) -> None:
        user_docs = (
            "docs/getting-started",
            "docs/guide",
            "docs/homes-and-rotation",
            "docs/sessions-and-maintenance",
            "docs/cli-reference",
        )
        for suffix in ("", ".en"):
            overview = (PROJECT_ROOT / f"README{suffix}.md").read_text()
            self.assertLessEqual(len(overview.splitlines()), 350)
            self.assertIn("](docs/README.md)", overview)
            combined = [overview]
            release = f"https://github.com/Telecaster2147/CodexDeck/releases/tag/v{VERSION}"
            if "rc" in VERSION:
                self.assertIn(f"[{VERSION}](CHANGELOG.md#{VERSION.replace('.', '')})", overview)
                self.assertNotIn(release, overview)
                self.assertIn(f"## {VERSION}\n", (PROJECT_ROOT / "CHANGELOG.md").read_text())
            else:
                self.assertIn(release, overview)
            for doc in user_docs:
                self.assertIn(f"]({doc}{suffix}.md)", overview)
            for doc in user_docs:
                text = (PROJECT_ROOT / f"{doc}{suffix}.md").read_text()
                self.assertIn(f"](../README{suffix}.md)", text)
                self.assertIn("](README.md)", text)
                combined.append(text)
            joined = "\n".join(combined)
            for command in ("codex-s sync --dry-run", "codex-auto resume", "codexdeck doctor"):
                self.assertIn(command, joined)
        index = (PROJECT_ROOT / "docs/README.md").read_text()
        for page in sorted((PROJECT_ROOT / "docs").rglob("*.md")):
            relative = page.relative_to(PROJECT_ROOT / "docs").as_posix()
            if relative.startswith("releases/"):
                continue
            if relative == "README.md":
                continue
            with self.subTest(page=relative):
                self.assertIn(f"]({relative})", index)

    def test_public_docs_link_only_to_available_public_files(self) -> None:
        pages = [
            PROJECT_ROOT / "README.md",
            PROJECT_ROOT / "README.en.md",
            PROJECT_ROOT / "CHANGELOG.md",
            PROJECT_ROOT / "CONTRIBUTING.md",
            PROJECT_ROOT / "management" / "README.md",
        ]
        pages.extend(p for p in (PROJECT_ROOT / "docs").rglob("*.md") if "releases" not in p.relative_to(PROJECT_ROOT).parts)
        for page in pages:
            text = page.read_text()
            self.assertNotIn("docs/reference/management.md", text)
            for link in re.findall(r"\]\(([^)]+)\)", text):
                if "://" in link or link.startswith("#"):
                    continue
                target = (page.parent / link.split("#")[0]).resolve()
                with self.subTest(page=page.name, link=link):
                    self.assertTrue(target.is_relative_to(PROJECT_ROOT))
                    self.assertTrue(target.exists())
                    self.assertFalse(
                        {".local", "development", "maintainers"} & set(
                            target.relative_to(PROJECT_ROOT).parts
                        )
                    )

    def test_issue_templates_are_available(self) -> None:
        for name in ("installation.yml", "runtime.yml", "compatibility.yml"):
            self.assertTrue((PROJECT_ROOT / ".github/ISSUE_TEMPLATE" / name).is_file())

    def test_monitor_engine_state_has_one_declared_owner(self) -> None:
        tree = ast.parse((PROJECT_ROOT / "src" / "codexdeck" / "engine.py").read_text())
        monitor_engine = next(
            node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "MonitorEngine"
        )
        initializer = next(
            node
            for node in monitor_engine.body
            if isinstance(node, ast.FunctionDef) and node.name == "__init__"
        )
        initialized: set[str] = set()
        for node in ast.walk(initializer):
            targets: list[ast.expr] = []
            if isinstance(node, ast.Assign):
                targets.extend(node.targets)
            elif isinstance(node, ast.AnnAssign):
                targets.append(node.target)
            for target in targets:
                if (
                    isinstance(target, ast.Attribute)
                    and isinstance(target.value, ast.Name)
                    and target.value.id == "self"
                ):
                    initialized.add(target.attr)

        declared = engine_state_fields()
        self.assertEqual(len(declared), len(set(declared)))
        self.assertEqual(set(declared), initialized)
        self.assertTrue(all(owner.lifecycle for owner in ENGINE_STATE_OWNERS))
        self.assertTrue(all(owner.publication_boundary for owner in ENGINE_STATE_OWNERS))

    def test_engine_mixins_declare_shared_state_without_owning_initializers(self) -> None:
        for relative, class_name in (
            ("src/codexdeck/engine_collectors.py", "CollectorStagesMixin"),
            ("src/codexdeck/engine_refresh.py", "FastRefreshMixin"),
            ("src/codexdeck/engine_sampling.py", "InstanceSamplingMixin"),
        ):
            with self.subTest(module=relative):
                tree = ast.parse((PROJECT_ROOT / relative).read_text())
                mixin = next(
                    node
                    for node in tree.body
                    if isinstance(node, ast.ClassDef) and node.name == class_name
                )
                self.assertFalse(
                    any(
                        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                        and node.name == "__init__"
                        for node in mixin.body
                    )
                )
                annotations = {
                    node.target.id
                    for node in mixin.body
                    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)
                }
                self.assertTrue(annotations)
                state_annotations = {name for name in annotations if not name.startswith("_")}
                self.assertLessEqual(state_annotations, set(engine_state_fields()))

    def test_large_modules_do_not_exceed_reviewed_line_budgets(self) -> None:
        baseline = json.loads(
            (PROJECT_ROOT / "tools" / "quality_baseline.json").read_text()
        )
        self.assertEqual(baseline["schema_version"], 1)
        self.assertEqual(baseline["review_threshold"]["ruff_hard_limit"], 44)
        limit = baseline["python_module_line_limit"]
        for root in ("src", "management/src", "tests", "management/tests", "tools"):
            for path in (PROJECT_ROOT / root).rglob("*.py"):
                with self.subTest(module=path.relative_to(PROJECT_ROOT)):
                    self.assertLessEqual(len(path.read_text().splitlines()), limit)

    def test_complex_function_baseline_points_to_existing_symbols(self) -> None:
        baseline = json.loads(
            (PROJECT_ROOT / "tools" / "quality_baseline.json").read_text()
        )
        by_module: dict[str, set[str]] = {}
        for path in (PROJECT_ROOT / "src").rglob("*.py"):
            module = ".".join(path.relative_to(PROJECT_ROOT / "src").with_suffix("").parts)
            tree = ast.parse(path.read_text())
            names: set[str] = set()
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    names.add(f"{module}.{node.name}")
                elif isinstance(node, ast.ClassDef):
                    for member in node.body:
                        if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            names.add(f"{module}.{node.name}.{member.name}")
            by_module[module] = names
        all_names = set().union(*by_module.values())
        self.assertEqual(
            set(baseline["complex_functions"]) - all_names,
            set(),
        )


if __name__ == "__main__":
    unittest.main()
