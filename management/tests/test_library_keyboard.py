import asyncio
import sqlite3
from pathlib import Path

import pytest
from test_library import LibraryHarness
from test_sessions import CHILD, MAIN, library
from textual.widgets import DataTable

from codexdeck_management import library_data, tasks
from codexdeck_management.library import LibraryPage


@pytest.fixture
def sessions_for_keys(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / ".codex"))
    monkeypatch.setattr(tasks, "AUTO_DIR", tmp_path / "auto")
    (root,) = library(tmp_path, 1)
    with sqlite3.connect(root / "state_5.sqlite") as db:
        db.execute("ALTER TABLE threads ADD COLUMN cwd TEXT DEFAULT ''")
        db.execute("UPDATE threads SET cwd='/demo' WHERE id=?", (CHILD,))
    return library_data.read_library()


def test_search_auto_expansion_respects_folding(sessions_for_keys):
    async def check():
        app = LibraryHarness()
        async with app.run_test(size=(50, 20)) as pilot:
            page = app.query_one(LibraryPage)
            page._loaded(sessions_for_keys)
            table = page.query_one(DataTable)
            await pilot.press("slash", "d", "enter")
            assert app.focused is table and table.row_count == 2
            await pilot.press("right")
            assert page._current.thread == CHILD
            await pilot.press("left")
            assert table.row_count == 1 and page._current.thread == MAIN
            await pilot.resize_terminal(82, 24)
            assert table.row_count == 1
            await pilot.press("e")
            assert table.row_count == 2
            await pilot.press("E")
            assert table.row_count == 1
            await pilot.press("right")
            assert table.row_count == 2
            await pilot.press("slash", "backspace", "escape")
            assert table.row_count == 1 and app.focused is table

    asyncio.run(check())


def test_options_keyboard_does_not_mark_rows(sessions_for_keys):
    async def check():
        app = LibraryHarness()
        async with app.run_test(size=(50, 20)) as pilot:
            page = app.query_one(LibraryPage)
            page._loaded(sessions_for_keys)
            await pilot.press("o", "tab", "tab", "tab", "tab", "space")
            option = page.query_one("#library-subagents")
            assert app.focused is option and option.value and not page._checked
            await pilot.press("escape", "a")
            assert len(page._checked) == 1
            await pilot.press("A")
            assert len(page._checked) == 2

    asyncio.run(check())


@pytest.mark.parametrize("width", [50, 120])
def test_enter_scroll_and_return_keep_preview_target(sessions_for_keys, width):
    async def check():
        app = LibraryHarness()
        async with app.run_test(size=(width, 20)) as pilot:
            page = app.query_one(LibraryPage)
            page._loaded(sessions_for_keys)
            table = page.query_one(DataTable)
            scroll = page.query_one("#library-inspector-scroll")
            await pilot.press("right", "enter")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert app.focused is scroll
            await pilot.press("j")
            assert scroll.scroll_y > 0
            await pilot.press("k", "tab")
            assert app.focused is page.query_one("#library-health-toggle")
            await pilot.press("j", "enter")
            assert page.query_one("#library-health").display
            assert table.cursor_row == 0 and page._current == page._details
            await pilot.press("slash", "escape")
            assert app.focused is table and table.region.height > 0
            await pilot.press("j", "enter")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert page._details.thread == CHILD
            await pilot.press("e")
            assert table.region.height > 0 and page._current.thread == MAIN

    asyncio.run(check())


def test_terminal_ctrl_space_encodings_toggle_the_same_row(sessions_for_keys):
    from textual._xterm_parser import XTermParser

    async def check():
        app = LibraryHarness()
        async with app.run_test(size=(50, 20)) as pilot:
            page = app.query_one(LibraryPage)
            page._loaded(sessions_for_keys)
            await pilot.pause()
            for sequence, count in (("\x00", 1), ("\x1b[32;5u", 0)):
                event, = XTermParser().feed(sequence)
                app.post_message(event)
                await pilot.pause()
                assert len(page._checked) == count

    asyncio.run(check())
