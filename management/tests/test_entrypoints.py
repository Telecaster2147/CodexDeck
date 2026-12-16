import sys
from unittest.mock import Mock

import pytest

from codex_auto import cli, runner
from codexdeck_management import entrypoints


def test_menu_default_and_arguments(monkeypatch):
    fake = Mock(return_value=0)
    monkeypatch.setattr(runner, "main", fake)
    monkeypatch.setattr(sys, "argv", ["codex-a"])
    assert entrypoints.auto_menu() == 0
    fake.assert_called_once_with(["-ac"])
    sys.argv.extend(["list"])
    entrypoints.auto_menu()
    fake.assert_called_with(["list"])


def test_native_always_bypasses_auto(monkeypatch):
    monkeypatch.setattr(cli, "resolve_real_codex", lambda: "/native/codex")
    monkeypatch.setattr(sys, "argv", ["codex-r", "resume", "two words"])
    launch = Mock(side_effect=SystemExit(0))
    monkeypatch.setattr(entrypoints.os, "execv", launch)
    with pytest.raises(SystemExit):
        entrypoints.native()
    launch.assert_called_once_with("/native/codex", ["/native/codex", "resume", "two words"])
