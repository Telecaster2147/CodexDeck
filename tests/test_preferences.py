from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from codexdeck.preferences import (  # noqa: E402
    THEMES,
    CodexDeckPreferences,
    load_preferences,
    preferences_path,
    save_preferences,
)
from codexdeck.presentation.tui.theme import THEME_ORDER  # noqa: E402


class PreferencesTests(unittest.TestCase):
    def test_path_uses_xdg_config_home(self) -> None:
        self.assertEqual(
            preferences_path({"XDG_CONFIG_HOME": "/tmp/config-root"}),
            Path("/tmp/config-root/codexdeck/preferences.json"),
        )

    def test_invalid_roots_use_home_and_writes_are_private(self) -> None:
        default = Path.home() / ".config/codexdeck/preferences.json"
        for raw in ("", "relative", "~/.config", "../elsewhere"):
            self.assertEqual(preferences_path({"XDG_CONFIG_HOME": raw}), default)
        with TemporaryDirectory() as temp:
            base = Path(temp)
            base.chmod(0o750)
            path = preferences_path({"XDG_CONFIG_HOME": str(base / "config")})
            self.assertFalse(path.parent.exists())
            save_preferences(CodexDeckPreferences(), path)
            self.assertEqual(base.stat().st_mode & 0o777, 0o750)
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_round_trip_and_invalid_file_default(self) -> None:
        with TemporaryDirectory() as temp:
            path = Path(temp) / "nested" / "preferences.json"
            preferences = CodexDeckPreferences(
                startup_animation=False,
                group_sessions=False,
                show_hidden_sessions=True,
                follow_output=False,
                notifications=False,
                theme="textual-light",
                language="en",
            )
            saved = save_preferences(preferences, path)
            self.assertEqual(saved, path)
            self.assertEqual(load_preferences(path), preferences)
            self.assertEqual(
                json.loads(path.read_text(encoding="utf-8")),
                {
                    "startup_animation": False,
                    "group_sessions": False,
                    "show_hidden_sessions": True,
                    "follow_output": False,
                    "notifications": False,
                    "theme": "textual-light",
                    "language": "en",
                },
            )

            path.write_text("not-json", encoding="utf-8")
            self.assertEqual(load_preferences(path), CodexDeckPreferences())

            path.write_bytes(b'{"theme":"\xff"}')
            self.assertEqual(load_preferences(path), CodexDeckPreferences())

    def test_backward_compatible_missing_language_and_curated_themes(self) -> None:
        self.assertEqual(THEMES, set(THEME_ORDER))
        with TemporaryDirectory() as temp:
            path = Path(temp) / "preferences.json"
            for theme_name in THEME_ORDER:
                self.assertIn(theme_name, THEMES)
                path.write_text(json.dumps({"theme": theme_name}), encoding="utf-8")
                loaded = load_preferences(path)
                self.assertEqual(loaded.theme, theme_name)
                self.assertEqual(loaded.language, "zh")

    def test_invalid_or_partial_values_fall_back_per_field(self) -> None:
        with TemporaryDirectory() as temp:
            path = Path(temp) / "preferences.json"
            path.write_text(
                json.dumps(
                    {
                        "startup_animation": False,
                        "group_sessions": "no",
                        "theme": "unknown",
                        "language": "fr",
                        "default_tab": "legacy-pane",
                    }
                ),
                encoding="utf-8",
            )

            preferences = load_preferences(path)

            self.assertFalse(preferences.startup_animation)
            self.assertTrue(preferences.group_sessions)
            self.assertEqual(preferences.theme, "codexdeck-blue")
            self.assertEqual(preferences.language, "zh")
