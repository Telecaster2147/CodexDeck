"""Shortcut help, startup and bilingual settings."""

from __future__ import annotations

import unittest

from codexdeck.presentation.tui.textual_app import (
    CodexDeckApp,
    StartupOverlay,
    binding_key_label,
    keyboard_reference,
    startup_renderable,
)
from codexdeck.presentation.tui.theme import LIGHT_STATE_COLORS, THEME_ORDER, state_colors
from tests.test_tui import PROJECT_ROOT, FakeEngine, make_snapshot, render_plain


class ControlsTests(unittest.IsolatedAsyncioTestCase):
    """Shortcut help, startup and bilingual settings."""

    async def test_removed_display_shortcuts_have_no_actions(self) -> None:
        snapshot = make_snapshot(1)
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)

        keys = {binding.key for binding in app.BINDINGS}
        self.assertNotIn("comma", keys)
        self.assertNotIn("a", keys)
        self.assertNotIn("o", keys)
        self.assertNotIn("x", keys)
        self.assertIn("exclamation_mark", keys)
        self.assertIn("y", keys)

        async with app.run_test(size=(120, 36)) as pilot:
            grouped = app.grouped
            await pilot.press(",", "a")
            await pilot.pause()
            self.assertEqual(len(app.screen_stack), 1)
            self.assertEqual(app.grouped, grouped)

    def test_help_and_readme_follow_application_bindings(self) -> None:
        readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
        guide_zh = (PROJECT_ROOT / "docs" / "guide.md").read_text(encoding="utf-8")
        guide_en = (PROJECT_ROOT / "docs" / "guide.en.md").read_text(encoding="utf-8")
        self.assertIn("docs/guide.md", readme)
        reference = keyboard_reference()
        for binding in CodexDeckApp.BINDINGS:
            label = binding_key_label(binding.key)
            self.assertIn(label, reference)
            self.assertIn(f"`{label}`", guide_zh)
        for removed in ("Operational", "Diagnostic", "显示设置", "辅助进程"):
            self.assertNotIn(removed, reference)
        for environment in ("tmux", "VS Code", "普通终端", "SSH", "线索不足"):
            self.assertIn(environment, reference)
        self.assertIn("不接管 PTY", reference)

        reference_en = keyboard_reference("en")
        for binding in CodexDeckApp.BINDINGS:
            label = binding_key_label(binding.key)
            self.assertIn(label, reference_en)
            self.assertIn(f"`{label}`", guide_en)
        self.assertIn("strictly read-only", reference_en)

    async def test_curated_themes_and_light_startup_are_supported(self) -> None:
        snapshot = make_snapshot(1)
        app = CodexDeckApp(FakeEngine(snapshot), snapshot, sampling=False)
        async with app.run_test(size=(120, 30)) as pilot:
            for theme_name in THEME_ORDER:
                app.theme = theme_name
                await pilot.pause()
                self.assertEqual(app.current_theme.name, theme_name)
                colors = state_colors(app.current_theme.dark, theme_name)
                rendered = render_plain(
                    startup_renderable(2, colors=colors, language="en"),
                    width=120,
                )
                self.assertIn("READ-ONLY PROCESS OBSERVATORY", rendered)
            light_text = startup_renderable(1, dark=False, theme_name="textual-light")
            self.assertTrue(any(LIGHT_STATE_COLORS["info"] in span.style for span in light_text.spans))
            self.assertFalse(any("#67d8ff" in span.style or "#1e293b" in span.style for span in light_text.spans))

    async def test_startup_overlay_dismisses_immediately_on_keypress(self) -> None:
        snapshot = make_snapshot(1)
        app = CodexDeckApp(
            FakeEngine(snapshot),
            snapshot,
            sampling=False,
            startup_animation=True,
        )
        app.STARTUP_DURATION = 5.0
        async with app.run_test(size=(120, 30)) as pilot:
            overlay = app.query_one(StartupOverlay)
            self.assertTrue(overlay.display)
            await pilot.press("space")
            await pilot.pause()
            self.assertFalse(overlay.display)
