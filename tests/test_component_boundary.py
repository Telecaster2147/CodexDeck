"""Management is an opt-in, matched companion to the read-only monitor."""
import io
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from types import SimpleNamespace
from unittest.mock import Mock, patch

from codexdeck import cli
from codexdeck.config import VERSION
from codexdeck.presentation.tui import controller


class ComponentBoundaryTests(unittest.TestCase):
    def test_cli_import_does_not_load_interactive_widgets(self):
        subprocess.run(
            [
                sys.executable, "-c",
                "import sys, codexdeck.cli; "
                "assert not {'textual', 'codexdeck.engine'}.intersection(sys.modules)",
            ],
            check=True,
        )

    def test_missing_distribution_runs_monitor(self):
        with patch.object(controller, "find_spec", return_value=None), patch.object(
            controller, "run_textual_tui"
        ) as run:
            engine = Mock()
            controller.run_tui(engine, True, False)
            run.assert_called_once_with(engine, True, False, False)

    def test_incompatible_component_is_not_started(self):
        component = SimpleNamespace(__version__="older")
        with patch.object(controller, "find_spec"), patch.object(
            controller, "import_module", return_value=component,
        ) as imports, patch.object(controller, "run_textual_tui") as run:
            controller.run_tui(Mock(), True, False)
            run.assert_called_once()
            imports.assert_called_once_with("codexdeck_management")

    def test_matching_dashboard_selected(self):
        component = SimpleNamespace(__version__=VERSION, run_dashboard=Mock())
        with patch.object(controller, "find_spec"), patch.object(
            controller, "import_module", return_value=component,
        ):
            engine = Mock()
            controller.run_tui(engine, False, True, True)
            component.run_dashboard.assert_called_once_with(engine, False, True, True)

    def test_root_help_lists_management_without_loading_it(self):
        output = io.StringIO()
        with (
            patch.object(cli, "import_module") as imports,
            redirect_stdout(output),
            self.assertRaises(SystemExit) as raised,
        ):
            cli.main(["--help"])
        self.assertEqual(raised.exception.code, 0)
        for command in ("monitor", "doctor", "export", "auto", "sessions", "clean"):
            self.assertRegex(output.getvalue(), rf"(?m)^\s+{command}\s+")
        imports.assert_not_called()

    def test_management_arguments_and_exit_status_are_forwarded(self):
        commands = (
            ("auto", "codex_auto.runner", ["resume", "two words", "--", "--help"]),
            ("sessions", "codexdeck_management.sessions", ["sync", "--dry-run", "--json"]),
            ("clean", "codexdeck_management.clean", ["--home", "a path", "--json"]),
        )
        for command, module, arguments in commands:
            with self.subTest(command=command):
                component = SimpleNamespace(__version__=VERSION)
                entry = Mock(return_value=7)
                modules = {"codexdeck_management": component, module: SimpleNamespace(main=entry)}
                with (
                    patch.object(cli, "import_module", side_effect=modules.__getitem__),
                    patch.object(cli, "required_commands_available") as monitor_check,
                    patch.object(cli.sys, "argv", ["codexdeck", command, *arguments]),
                ):
                    self.assertEqual(cli.run(), 7)
                entry.assert_called_once_with(arguments)
                monitor_check.assert_not_called()

    def test_monitor_only_commands_provide_full_install_guidance(self):
        for command in ("auto", "sessions", "clean"):
            error = io.StringIO()
            with (
                self.subTest(command=command),
                patch.object(cli, "import_module", side_effect=ModuleNotFoundError),
                redirect_stderr(error),
            ):
                self.assertEqual(cli.main([command, "--help"]), 1)
            self.assertIn(f"codexdeck {command}", error.getvalue())
            self.assertIn("--profile full", error.getvalue())

    def test_incompatible_management_is_rejected_before_loading_entry(self):
        component = SimpleNamespace(__version__="older")
        with (
            patch.object(cli, "import_module", return_value=component) as imports,
            redirect_stderr(io.StringIO()) as error,
        ):
            self.assertEqual(cli.main(["sessions", "list"]), 1)
        imports.assert_called_once_with("codexdeck_management")
        self.assertIn(f"codexdeck-management {VERSION}", error.getvalue())
