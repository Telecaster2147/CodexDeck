import asyncio
from unittest.mock import patch

from test_library import LibraryHarness
from test_sessions import library
from textual.widgets import DataTable, Input

from codexdeck_management import library_data, tasks
from codexdeck_management.library import LibraryPage, _tree_prefixes


def test_prefixes_preserve_filtered_depth_gaps():
    depth = [1, 3, 4, 3, 2, 1, 2, 4, 2]
    assert _tree_prefixes([(None, level) for level in depth]) == [
        "├─ ", "│ │ ├─ ", "│ │ │ └─ ", "│ │ └─ ", "│ └─ ",
        "└─ ", "  ├─ ", "  │   └─ ", "  └─ ",
    ]


def test_selection_updates_only_changed_marks(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / ".codex"))
    monkeypatch.setattr(tasks, "AUTO_DIR", tmp_path / "auto")
    library(tmp_path, 1)
    data = library_data.read_library()

    async def check():
        app = LibraryHarness()
        async with app.run_test(size=(80, 26)) as pilot:
            page = app.query_one(LibraryPage)
            page._loaded(data)
            page.action_toggle_all_branches()
            await pilot.pause()
            table = page.query_one(DataTable)
            assert table.row_count == 2
            with patch.object(table, "update_cell", wraps=table.update_cell) as update:
                page.action_toggle_row()
                assert update.call_count == 1
                page._marks()
                assert update.call_count == 1
                page.action_clear_selection()
                assert update.call_count == 2
            with patch.object(page, "_draw", wraps=page._draw) as draw:
                page.filters()
                await pilot.pause()
                assert draw.call_count == 0
                search = page.query_one("#library-workspace", Input)
                search.value = "old"
                page.filters()
                search.value = "current"
                page.filters()
                await pilot.pause()
                assert draw.call_count == 1
                assert table.row_count == 0

            search.value = ""
            page.filters()
            with patch("codexdeck_management.library.present_plans") as preview:
                page._preview()
                preview.assert_not_called()
            assert table.row_count == 2

    asyncio.run(check())
