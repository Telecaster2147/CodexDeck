import asyncio
import json
import sqlite3
import time
from pathlib import Path
from uuid import UUID

import pytest
from test_sessions import CHILD, MAIN, library
from textual.app import App, ComposeResult
from textual.widgets import Button, Checkbox, DataTable, Input, Select, Static

from codexdeck_management import library_data, tasks
from codexdeck_management.library import LibraryPage


def test_library_groups_shared_body_and_keeps_independent_same_id(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / ".codex"))
    first, shared, independent = library(tmp_path, 3)
    (shared / "sessions").symlink_to(first / "sessions")
    (shared / "archived_sessions").symlink_to(first / "archived_sessions")
    (independent / "sessions").mkdir()
    original = next((first / "sessions").glob(f"*{MAIN}*"))
    extra = independent / "sessions" / original.name
    extra.write_bytes(original.read_bytes())
    with sqlite3.connect(independent / "state_5.sqlite") as db:
        db.execute(
            "INSERT INTO threads VALUES(?,?,?,?,?,?,?,?)",
            (MAIN, str(extra), 99, "cli", "user", 0, "openai", "independent"),
        )
    data = library_data.read_library()
    rows = [entry for entry in data.entries if entry.thread == MAIN]
    assert len(rows) == 2 and data.total_files == 4
    assert all(row.conflict for row in rows)
    assert rows[0].home == independent
    assert rows[1].missing == {shared}
    assert len([entry for entry in data.entries if entry.thread == CHILD and entry.path]) == 1
    detail, _, command = library_data.detail(rows[1], first)
    assert "缺失 SQLite 索引" in detail
    assert "Goal" in detail
    assert MAIN in command
    assert command.startswith("codex-auto --auto-home .codex ")


class LibraryHarness(App):
    CSS_PATH = Path(library_data.__file__).with_name("library.tcss")
    language = "zh"

    def compose(self) -> ComposeResult:
        yield LibraryPage()


def _add_session(
    home: Path,
    tid: str,
    *,
    cwd: str = "",
    updated_at: int = 10,
    thread_source: str = "user",
    parent_id: str | None = None,
    empty: bool = False,
) -> Path:
    path = home / "sessions" / f"rollout-{tid}.jsonl"
    meta = {
        "type": "session_meta",
        "payload": {
            "id": tid,
            "source": "cli",
            "thread_source": thread_source,
            "cwd": cwd,
            **({"timestamp": "2020-01-01T00:00:00Z"} if empty else {}),
        },
    }
    lines = [json.dumps(meta)]
    if not empty:
        lines.append(json.dumps({"type": "response_item"}))
    path.write_text("\n".join(lines) + "\n")
    if empty:
        old = time.time() - 90000
        import os

        os.utime(path, (old, old))
    with sqlite3.connect(home / "state_5.sqlite") as db:
        db.execute(
            "INSERT INTO threads VALUES(?,?,?,?,?,?,?,?)",
            (tid, str(path), updated_at, "cli", thread_source, 0, "openai", None),
        )
        if parent_id:
            db.execute("INSERT INTO thread_spawn_edges VALUES(?,?)", (parent_id, tid))
    return path


def test_library_keyboard_detail_and_explicit_batch_scope(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / ".codex"))
    monkeypatch.setattr(tasks, "AUTO_DIR", tmp_path / "auto")
    library(tmp_path, 1)

    async def check():
        app = LibraryHarness()
        async with app.run_test(size=(80, 26)) as pilot:
            page = app.query_one(LibraryPage)
            page.refresh_page()
            await pilot.pause(0.2)
            table = page.query_one(DataTable)
            # Main tree defaults collapsed: only MAIN row displayed, CHILD grouped under it.
            assert table.row_count == 1
            assert len(page._visible) == 2
            table.focus()
            await pilot.press("enter")
            await pilot.pause(0.2)
            detail = page.query_one("#library-detail", Static)
            assert MAIN in str(detail.content)
            assert "show-details" in page.query_one("#library-area").classes
            await pilot.press("escape")
            assert "show-details" not in page.query_one("#library-area").classes

            # Space and ctrl+space toggle row check; u clears; A selects all matching.
            await pilot.press("space")
            assert len(page._checked) == 1
            assert "[x]" in str(table.get_cell_at((0, 0)))
            assert "已选 1" in str(page.query_one("#library-summary", Static).content)
            await pilot.press("ctrl+space")
            assert not page._checked
            assert "[ ]" in str(table.get_cell_at((0, 0)))
            await pilot.press("A")
            assert len(page._checked) == 2
            await pilot.press("u")
            assert not page._checked

            await pilot.click("#library-select-all")
            assert len(page._checked) == 2
            page.query_one("#library-workspace", Input).value = "a missing workspace"
            await pilot.pause()
            assert table.row_count == 0 and not page._checked
            page.query_one("#library-workspace", Input).value = ""
            page.query_one("#library-category", Select).value = "archived"
            await pilot.pause()
            assert table.row_count == 1

    asyncio.run(check())


def test_subagent_expand_collapse_and_search_auto_expand(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / ".codex"))
    monkeypatch.setattr(tasks, "AUTO_DIR", tmp_path / "auto")
    (root,) = library(tmp_path, 1)
    second_main = str(UUID(int=20))
    _add_session(root, second_main, cwd="/ws/alpha", updated_at=50)
    with sqlite3.connect(root / "state_5.sqlite") as db:
        db.execute("ALTER TABLE threads ADD COLUMN cwd TEXT DEFAULT ''")
        db.execute("UPDATE threads SET cwd=? WHERE id=?", ("/ws/parent", MAIN))
        db.execute("UPDATE threads SET cwd=? WHERE id=?", ("/ws/sub-target", CHILD))
        db.execute("UPDATE threads SET cwd=? WHERE id=?", ("/ws/alpha", second_main))

    async def check():
        app = LibraryHarness()
        async with app.run_test(size=(100, 26)) as pilot:
            page = app.query_one(LibraryPage)
            page._loaded(library_data.read_library())
            await pilot.pause(0.05)
            table = page.query_one(DataTable)
            table.focus()
            assert table.row_count == 2  # second_main + MAIN (collapsed)

            # Move to MAIN row (row 1, updated_at=1 < 50)
            await pilot.press("j")
            await pilot.pause(0.05)
            assert page._current is not None and page._current.thread == MAIN

            # Right arrow expands subagents; left arrow collapses.
            await pilot.press("right")
            await pilot.pause(0.05)
            assert table.row_count == 3
            await pilot.press("left")
            await pilot.pause(0.05)
            assert table.row_count == 2

            # 'e' expands, moving into child with 'j' then pressing 'e' collapses back to parent.
            await pilot.press("e")
            await pilot.pause(0.05)
            assert table.row_count == 3
            await pilot.press("j")
            await pilot.pause(0.05)
            assert page._current is not None and page._current.thread == CHILD
            await pilot.press("e")
            await pilot.pause(0.05)
            assert table.row_count == 2
            assert page._current is not None and page._current.thread == MAIN

            # 'E' expands all / collapses all.
            await pilot.press("E")
            await pilot.pause(0.05)
            assert table.row_count == 3
            await pilot.press("E")
            await pilot.pause(0.05)
            assert table.row_count == 2

            # Workspace search matching a subagent auto-expands its parent branch.
            await pilot.press("slash")
            assert app.focused is page.query_one("#library-workspace", Input)
            page.query_one("#library-workspace", Input).value = "sub-target"
            await pilot.pause(0.05)
            assert table.row_count == 2  # MAIN parent + matching CHILD subagent
            assert CHILD in {page._visible[k].thread for k in page._displayed_keys}

            # Clearing search restores collapsed default.
            page.query_one("#library-workspace", Input).value = ""
            await pilot.pause(0.05)
            assert table.row_count == 2

    asyncio.run(check())


def test_wide_auto_preview_debounce_stale_and_bilingual_hooks(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / ".codex"))
    monkeypatch.setattr(tasks, "AUTO_DIR", tmp_path / "auto")
    (root,) = library(tmp_path, 1)
    second_main = str(UUID(int=21))
    _add_session(root, second_main, cwd="/ws/beta", updated_at=50)

    calls: list[str] = []
    real_detail = library_data.detail

    def tracked_detail(entry, home, *, lang="zh"):
        calls.append(entry.thread)
        return real_detail(entry, home, lang=lang)

    monkeypatch.setattr(library_data, "detail", tracked_detail)

    copied: list[str] = []

    async def check():
        app = LibraryHarness()
        monkeypatch.setattr(app, "copy_to_clipboard", copied.append)
        async with app.run_test(size=(120, 30)) as pilot:
            page = app.query_one(LibraryPage)
            page._loaded(library_data.read_library())
            await pilot.pause(0.25)
            assert page._details is not None
            assert second_main in str(page.query_one("#library-detail", Static).content)
            assert "show-details" not in page.query_one("#library-area").classes

            calls.clear()
            table = page.query_one(DataTable)
            table.focus()
            # Advance only the preview timers explicitly. Pilot key dispatch can
            # exceed the debounce interval under concurrent test workloads.
            from unittest.mock import Mock

            timers = []
            schedule = page.set_timer

            def capture(delay, callback, **kwargs):
                if delay != 0.15:
                    return schedule(delay, callback, **kwargs)
                timer = Mock()
                timers.append((timer, callback))
                return timer

            with monkeypatch.context() as patch:
                patch.setattr(page, "set_timer", capture)
                for key in ("j", "k", "j"):
                    await pilot.press(key)
                    await pilot.pause()
            assert len(timers) == 2  # Returning to the already visible row needs no timer.
            assert all(timer.stop.called for timer, _ in timers[:-1])
            assert not timers[-1][0].stop.called
            assert calls == []
            timers[-1][1]()
            for _ in range(50):
                if page._details and page._details.thread == MAIN:
                    break
                await pilot.pause(0.02)
            assert calls == [MAIN]
            assert MAIN in str(page.query_one("#library-detail", Static).content)

            # Stale completion with older seq is ignored.
            old_item = next(item for item in page._visible.values() if item.thread == second_main)
            page._apply_detail(old_item, ("STALE", "", "\n"), "zh", page._preview_seq - 1, False)
            assert "STALE" not in str(page.query_one("#library-detail", Static).content)

            # Copy ID (y) and copy resume (Y).
            await pilot.press("y", "Y")
            assert copied[0] == MAIN
            assert MAIN in copied[1]

            # Bilingual hooks + Dashboard interface.
            assert page.footer_hints("zh")
            assert page.footer_hints("en")
            assert len(page.palette_commands("en")) >= 10
            page.apply_language("en")
            await pilot.pause(0.25)
            assert "Body" in str(page.query_one("#library-detail", Static).content)
            assert "Main" in str(page.query_one("#library-summary", Static).content)

    asyncio.run(check())


def test_empty_view_isolation_and_banner(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / ".codex"))
    monkeypatch.setattr(tasks, "AUTO_DIR", tmp_path / "auto")
    (root,) = library(tmp_path, 1)
    empty_id = str(UUID(int=99))
    _add_session(root, empty_id, updated_at=99, empty=True)

    async def check():
        app = LibraryHarness()
        async with app.run_test(size=(110, 28)) as pilot:
            page = app.query_one(LibraryPage)
            page._loaded(library_data.read_library())
            await pilot.pause(0.05)
            # main & all must exclude empty sessions.
            assert empty_id not in {e.thread for e in page._visible.values()}
            select = page.query_one("#library-category", Select)
            select.value = "all"
            await pilot.pause(0.05)
            assert empty_id not in {e.thread for e in page._visible.values()}

            # empty shows only empty sessions, banner, and dedicated button.
            select.value = "empty"
            await pilot.pause(0.22)
            assert [e.thread for e in page._visible.values()] == [empty_id]
            assert page.query_one("#empty-banner", Static).display
            assert page.query_one("#empty-preview", Button).display
            assert not page.query_one("#library-actions").display
            assert not page.query_one("#library-options").display

            page.query_one(DataTable).focus()
            await pilot.press("space")
            await pilot.pause(0.05)
            assert "已选 1 条" in str(page.query_one("#empty-preview", Button).label)

            # Switching back clears invisible selection, details, and resume command.
            select.value = "main"
            await pilot.pause(0.05)
            assert not page._checked
            assert page._details is None
            assert not page._command

    asyncio.run(check())


@pytest.mark.parametrize("height", [17, 20])
def test_all_controls_fit_supported_widths(height, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / ".codex"))
    monkeypatch.setattr(tasks, "AUTO_DIR", tmp_path / "auto")
    (root,) = library(tmp_path, 1)
    _add_session(root, str(UUID(int=99)), updated_at=99, empty=True)

    async def check():
        app = LibraryHarness()
        async with app.run_test(size=(50, height)) as pilot:
            page = app.query_one(LibraryPage)
            page._loaded(library_data.read_library())
            for width in (50, 60, 72, 80, 96, 120):
                await pilot.resize_terminal(width, height)
                await pilot.pause(0.05)
                for mode in ("main", "empty"):
                    page.query_one("#library-category", Select).value = mode
                    await pilot.pause(0.05)
                    assert page.query_one(DataTable).region.height >= 4
                    assert page.query_one(DataTable).max_scroll_x == 0, f"h-overflow at {width}x{height}"
                    for selector in ("#library-select-all", "#library-select-none", "#library-refresh"):
                        btn = page.query_one(selector, Button)
                        assert btn.region.right <= width, f"{selector} overflow at {width}x{height}"
                        assert btn.region.bottom <= height
                    if mode == "main":
                        preview = page.query_one("#library-preview", Button)
                        assert preview.region.right <= width
                        assert preview.region.bottom <= height
                        if width < 96:
                            page.action_toggle_options()
                            await pilot.pause(0.05)
                            for cb_id in ("#library-subagents", "#library-this-tree"):
                                cb = page.query_one(cb_id, Checkbox)
                                assert cb.region.right <= width
                                assert cb.region.bottom <= height
                            page.action_toggle_options()
                    else:
                        empty_btn = page.query_one("#empty-preview", Button)
                        assert empty_btn.region.right <= width
                        assert empty_btn.region.bottom <= height

    asyncio.run(check())


@pytest.mark.parametrize("size", [(50, 20), (110, 32)])
def test_click_session_toggles_its_own_branch(tmp_path, monkeypatch, size):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / ".codex"))
    monkeypatch.setattr(tasks, "AUTO_DIR", tmp_path / "auto")
    (root,) = library(tmp_path, 1)
    _add_session(root, str(UUID(int=20)), cwd="/ws/alpha", updated_at=50)

    async def check():
        app = LibraryHarness()
        async with app.run_test(size=size) as pilot:
            page = app.query_one(LibraryPage)
            page._loaded(library_data.read_library())
            await pilot.pause()
            table = page.query_one(DataTable)
            assert table.row_count == 2 and table.cursor_row == 0
            opened = []
            monkeypatch.setattr(page, "_open_detail", lambda item, **kw: None if kw else opened.append(item.thread))
            x = table.content_region.x - table.region.x + 8
            y = table.content_region.y - table.region.y + table.header_height + 1
            assert await pilot.click(table, offset=(x, y))
            assert table.row_count == 3 and page._current.thread == MAIN
            assert await pilot.click(table, offset=(x, y))
            assert table.row_count == 2 and table.cursor_row == 1
            await pilot.press("e")
            assert table.row_count == 3
            assert await pilot.click(table, offset=(x, y + 1))
            assert table.row_count == 3 and page._current.thread == CHILD
            assert await pilot.click(table, offset=(x, y))
            assert table.row_count == 2 and not page._checked and not opened
            await pilot.press("enter")
            assert opened == [MAIN]

    asyncio.run(check())


def test_index_status_button_labels_and_fit(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / ".codex"))
    monkeypatch.setattr(tasks, "AUTO_DIR", tmp_path / "auto")
    (root,) = library(tmp_path, 1)
    _add_session(root, str(UUID(int=25)), cwd="/ws/healthy", updated_at=50)

    async def check():
        app = LibraryHarness()
        async with app.run_test(size=(100, 30)) as pilot:
            page = app.query_one(LibraryPage)
            page._loaded(library_data.read_library())
            await pilot.pause(0.25)
            # 100x30 enters 2-col wide split and keeps full Per-Home Sync Status label without overflow.
            assert not page.has_class("library-compact")
            insp = page.query_one("#library-inspector")
            btn = page.query_one("#library-health-toggle", Button)
            assert str(btn.label) == "▸ 各 Home 同步状态"
            for bid in ("#library-health-toggle", "#library-copy-id", "#library-copy-resume"):
                assert page.query_one(bid, Button).region.right <= insp.content_region.right

            page.apply_language("en")
            await pilot.pause(0.25)
            assert str(btn.label) == "▸ Per-Home Sync Status"
            for bid in ("#library-health-toggle", "#library-copy-id", "#library-copy-resume"):
                assert page.query_one(bid, Button).region.right <= insp.content_region.right

            # 102x30 English split must not clip Resume Y.
            await pilot.resize_terminal(102, 30)
            await pilot.pause(0.05)
            for bid in ("#library-health-toggle", "#library-copy-id", "#library-copy-resume"):
                assert page.query_one(bid, Button).region.right <= insp.content_region.right

            # 120x34 shows full Per-Home Sync Status labels and fits cleanly.
            await pilot.resize_terminal(120, 34)
            await pilot.pause(0.05)
            assert str(btn.label) == "▸ Per-Home Sync Status"
            for bid in ("#library-health-toggle", "#library-copy-id", "#library-copy-resume"):
                assert page.query_one(bid, Button).region.right <= insp.content_region.right
            page.apply_language("zh")
            await pilot.pause(0.25)
            assert str(btn.label) == "▸ 各 Home 同步状态"
            assert not btn.disabled

            # Clicking health toggle flips arrow indicator and open class.
            await pilot.click("#library-health-toggle")
            await pilot.pause(0.05)
            assert str(btn.label) == "▾ 各 Home 同步状态"
            assert btn.has_class("health-open")
            assert page.query_one("#library-health", Static).display

            # 50x20 tight bilingual labels and shortcut suffixes.
            await pilot.resize_terminal(50, 20)
            await pilot.pause(0.05)
            page.apply_language("zh")
            await pilot.pause(0.05)
            assert str(btn.label) in {"▸ 同步", "▾ 同步"}
            assert str(page.query_one("#library-copy-resume", Button).label) == "恢复 Y"
            assert str(page.query_one("#library-options-btn", Button).label) == "选项 o"
            page.apply_language("en")
            await pilot.pause(0.05)
            assert str(btn.label) in {"▸ Sync", "▾ Sync"}
            assert str(page.query_one("#library-return", Button).label) == "Back Esc"
            assert str(page.query_one("#library-options-btn", Button).label) == "Opts o"

    asyncio.run(check())


def test_copy_id_and_resume_never_copy_stale_detail_and_warn_unresumable(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / ".codex"))
    monkeypatch.setattr(tasks, "AUTO_DIR", tmp_path / "auto")
    (root,) = library(tmp_path, 1)
    second_main = str(UUID(int=22))
    empty_id = str(UUID(int=98))
    _add_session(root, second_main, cwd="/ws/second", updated_at=50)
    _add_session(root, empty_id, updated_at=99, empty=True)
    copied: list[str] = []

    async def check():
        app = LibraryHarness()
        monkeypatch.setattr(app, "copy_to_clipboard", copied.append)
        async with app.run_test(size=(80, 24)) as pilot:
            page = app.query_one(LibraryPage)
            page._loaded(library_data.read_library())
            await pilot.pause(0.1)
            # 80x24 must render 5 columns (matching en/zh).
            assert len(page._col_spec) == 5
            table = page.query_one(DataTable)
            table.focus()
            assert page._current is not None and page._current.thread == second_main

            # Open detail for second_main, return to list, move to MAIN, then y/Y.
            await pilot.press("enter")
            await pilot.pause(0.2)
            assert page._details is not None and page._details.thread == second_main
            await pilot.press("escape")
            await pilot.pause(0.05)
            await pilot.press("j")
            await pilot.pause(0.05)
            assert page._current is not None and page._current.thread == MAIN
            await pilot.press("y", "Y")
            assert copied[0] == MAIN
            assert MAIN in copied[1]

            # Wide split: moving cursor and pressing y/Y inside 150ms debounce copies new row.
            await pilot.resize_terminal(120, 30)
            await pilot.pause(0.25)
            assert page._details is not None and page._details.thread == MAIN
            copied.clear()
            await pilot.press("k")
            await pilot.press("y", "Y")
            assert copied[0] == second_main
            assert second_main in copied[1]

            # Empty session: Y gives status feedback and does not copy.
            copied.clear()
            page.query_one("#library-category", Select).value = "empty"
            await pilot.pause(0.1)
            table.focus()
            await pilot.press("Y")
            assert copied == []
            assert "空会话" in str(page.query_one("#library-status", Static).content)

    asyncio.run(check())


def test_escape_bubbles_from_table_and_category_updates_footer(tmp_path, monkeypatch):
    from textual.binding import Binding

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / ".codex"))
    monkeypatch.setattr(tasks, "AUTO_DIR", tmp_path / "auto")
    library(tmp_path, 1)

    class ShellHarness(LibraryHarness):
        BINDINGS = [Binding("escape", "back", "Back", show=False)]

        def __init__(self) -> None:
            super().__init__()
            self.back_calls = 0
            self.footer_updates = 0

        def action_back(self) -> None:
            self.back_calls += 1

        def _update_shortcut_footer(self) -> None:
            self.footer_updates += 1

    async def check():
        app = ShellHarness()
        async with app.run_test(size=(80, 24)) as pilot:
            page = app.query_one(LibraryPage)
            page._loaded(library_data.read_library())
            await pilot.pause(0.1)
            table = page.query_one(DataTable)

            # From search input, Esc focuses table without bubbling to back.
            page.query_one("#library-workspace", Input).focus()
            await pilot.press("escape")
            assert app.focused is table
            assert app.back_calls == 0

            # From compact details, Esc closes details without bubbling to back.
            await pilot.press("enter")
            await pilot.pause(0.2)
            assert page.query_one("#library-area").has_class("show-details")
            await pilot.press("escape")
            assert not page.query_one("#library-area").has_class("show-details")
            assert app.focused is table
            assert app.back_calls == 0

            # From table with no details overlay, Esc bubbles to Dashboard.action_back.
            await pilot.press("escape")
            assert app.back_calls == 1

            # Category change invokes app._update_shortcut_footer().
            before = app.footer_updates
            page.query_one("#library-category", Select).value = "archived"
            await pilot.pause(0.05)
            assert app.footer_updates > before

    asyncio.run(check())


def test_click_checkbox_column_and_narrow_summary_selection_first(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / ".codex"))
    monkeypatch.setattr(tasks, "AUTO_DIR", tmp_path / "auto")
    library(tmp_path, 1)

    async def check():
        app = LibraryHarness()
        async with app.run_test(size=(50, 20)) as pilot:
            page = app.query_one(LibraryPage)
            page._loaded(library_data.read_library())
            await pilot.pause(0.05)
            table = page.query_one(DataTable)
            x = table.content_region.x - table.region.x + 1
            y = table.content_region.y - table.region.y + table.header_height
            assert await pilot.click(table, offset=(x, y))
            await pilot.pause(0.05)
            assert len(page._checked) == 1
            # Branch should not have expanded on column-0 click.
            assert table.row_count == 1
            summary = str(page.query_one("#library-summary", Static).content)
            assert summary.startswith("已选 1 · ")
            page.apply_language("en")
            await pilot.pause(0.05)
            assert str(page.query_one("#library-summary", Static).content).startswith("1 sel · ")
            # Second click unchecks.
            assert await pilot.click(table, offset=(x, y))
            await pilot.pause(0.05)
            assert not page._checked

    asyncio.run(check())


def test_empty_states_and_live_theme_switch(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / ".codex"))
    monkeypatch.setattr(tasks, "AUTO_DIR", tmp_path / "auto")
    library(tmp_path, 1)

    async def check():
        app = LibraryHarness()
        async with app.run_test(size=(90, 24)) as pilot:
            page = app.query_one(LibraryPage)
            page._loaded(library_data.read_library())
            await pilot.pause(0.05)
            table = page.query_one(DataTable)
            table.focus()
            await pilot.press("space")
            dark_mark = table.get_cell_at((0, 0))
            dark_style = str(dark_mark.style)

            # Switching theme live re-renders [x] mark with light theme color.
            app.theme = "textual-light"
            await pilot.pause(0.05)
            light_mark = table.get_cell_at((0, 0))
            light_style = str(light_mark.style)
            assert dark_style and light_style and dark_style != light_style

            # Filter no-match shows empty state, updates detail placeholder, clears stale status.
            page._status("已复制会话 ID。")
            page.query_one("#library-workspace", Input).value = "no-such-workspace"
            await pilot.pause(0.05)
            empty_node = page.query_one("#library-empty-state", Static)
            assert empty_node.display
            assert "按 /" in str(empty_node.content)
            assert "移动光标" not in str(page.query_one("#library-detail", Static).content)
            assert str(page.query_one("#library-status", Static).content) == ""

            # Empty category message distinguishes category emptiness.
            page.query_one("#library-workspace", Input).value = ""
            page.query_one("#library-category", Select).value = "review"
            await pilot.pause(0.05)
            assert empty_node.display
            assert "自动评审" in str(empty_node.content)

    asyncio.run(check())


def test_multilevel_tree_prefixes_compact_badge_and_detail_format(tmp_path, monkeypatch):
    from rich.cells import cell_len

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / ".codex"))
    monkeypatch.setattr(tasks, "AUTO_DIR", tmp_path / "auto")
    first, shared = library(tmp_path, 2)
    (shared / "sessions").symlink_to(first / "sessions")
    (shared / "archived_sessions").symlink_to(first / "archived_sessions")
    child_a2 = str(UUID(int=41))
    child_a2_1 = str(UUID(int=42))
    child_a2_2 = str(UUID(int=43))
    child_b = str(UUID(int=44))
    child_b_1 = str(UUID(int=45))
    _add_session(first, child_a2, updated_at=20, thread_source="subagent", parent_id=MAIN)
    _add_session(first, child_a2_1, updated_at=21, thread_source="subagent", parent_id=child_a2)
    _add_session(first, child_a2_2, updated_at=22, thread_source="subagent", parent_id=child_a2)
    _add_session(first, child_b, updated_at=23, thread_source="subagent", parent_id=MAIN)
    _add_session(first, child_b_1, updated_at=24, thread_source="subagent", parent_id=child_b)

    # Verify library_data.detail uses peer.name and zh suggestion prefix.
    data = library_data.read_library()
    main_entry = next(e for e in data.entries if e.thread == MAIN)
    summary_zh, _, resume_zh = library_data.detail(main_entry, first, lang="zh")
    assert str(shared) not in summary_zh
    assert shared.name in summary_zh
    assert resume_zh.split("\n", 1)[1].startswith("建议：")

    async def check():
        app = LibraryHarness()
        app.language = "en"
        async with app.run_test(size=(72, 24)) as pilot:
            page = app.query_one(LibraryPage)
            page._loaded(data)
            await pilot.pause(0.05)
            table = page.query_one(DataTable)
            # At 72 cols (5 cols, narrow sess_w < 32), compact badge preserves trailing " !".
            col_widths = {key: width for key, _, width in page._col_spec}
            sess_w = col_widths["session"]
            root_cell = str(table.get_cell_at((0, 1)))
            assert "(+6)" in root_cell
            assert root_cell.endswith(" !")
            assert cell_len(root_cell) <= sess_w

            # Expand branch and check multi-level tree prefixes with continuation bars.
            table.focus()
            await pilot.press("e")
            await pilot.pause(0.05)
            cells = [str(table.get_cell_at((i, 1))) for i in range(1, table.row_count)]
            assert any(c.startswith("│ ├─ ") for c in cells), cells
            assert any(c.startswith("│ └─ ") for c in cells), cells
            assert any(c.startswith("└─ ") for c in cells), cells

    asyncio.run(check())


def test_library_ux_redesign_focus_scope_labels_and_empty_dedup(tmp_path, monkeypatch):
    from codexdeck.models import MonitorSnapshot

    from codex_auto import cli, constants, quota, quota_view
    from codexdeck_management import dashboard, panel, panel_data
    from codexdeck_management import library as ui

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / ".codex"))
    monkeypatch.setenv("CODEX_AUTO_DIR", str(tmp_path / "state"))
    (root,) = library(tmp_path, 1)
    second_main = str(UUID(int=30))
    _add_session(root, second_main, cwd="/ws/focus-test", updated_at=50)
    for mod in (constants, cli, quota_view, tasks, quota, panel, panel_data):
        monkeypatch.setattr(mod, "AUTO_DIR", tmp_path / "state", raising=False)
    monkeypatch.setattr(quota, "refresh_quota", lambda *a, **kw: pytest.fail("unexpected probe"))

    class Engine:
        interval = 2.0

        def pin_session(self, session):
            pass

    async def check():
        # 1. Standalone mount focuses #library-table directly, removes #library-guide & #library-history.
        harness = LibraryHarness()
        async with harness.run_test(size=(120, 34)) as pilot:
            page = harness.query_one(LibraryPage)
            await pilot.pause(0.05)
            assert harness.focused is page.query_one("#library-table", DataTable)
            assert not page.query("#library-guide")
            assert not page.query("#library-history")

            # Scope purity: default op is delete, only row/tree ops present, muted F4 hint shown.
            assert ui.OPERATIONS == ("delete", "prune-subagents", "repair-spawn-index")
            assert page.query_one("#library-action", Select).value == "delete"
            f4_hint = page.query_one("#library-f4-hint", Static)
            assert "按类别全局清理与跨 Home 同步请前往 F4 维护" in str(f4_hint.content)
            page.apply_language("en")
            await pilot.pause(0.05)
            assert "For global category cleanup & sync, use F4 Maintenance" in str(f4_hint.content)
            page.apply_language("zh")

            # Humanized 10 category labels.
            zh_opts = {val: lbl for lbl, val in ui._category_options("zh")}
            en_opts = {val: lbl for lbl, val in ui._category_options("en")}
            assert zh_opts["main"] == "主会话（含子代理）"
            assert zh_opts["all"] == "全部有效会话（不含空）"
            assert zh_opts["empty"] == "空会话（可单独清理）"
            assert zh_opts["review"] == "[诊断] 自动评审"
            assert zh_opts["unindexed"] == "[诊断] 缺少索引"
            assert en_opts["main"] == "Main Threads"
            assert en_opts["all"] == "All Active (excl. empty)"
            assert en_opts["ghost"] == "[Diag] Missing Files"
            assert en_opts["fork_ancestor"] == "[Diag] Fork Ancestors"

            # Deduplicated empty-state message: shown ONCE in #library-empty-state only.
            page._loaded(library_data.Library([tmp_path / ".codex"], [], 0, 0))
            await pilot.pause(0.05)
            empty_msg = "当前范围暂无会话。在终端运行 codex 或 codex-auto 后，历史对话会出现在这里。"
            assert str(page.query_one("#library-empty-state", Static).content) == empty_msg
            assert empty_msg not in str(page.query_one("#library-detail", Static).content)
            assert empty_msg not in str(page.query_one("#library-status", Static).content)
            assert str(page.query_one("#library-status", Static).content) == ""

            # Control density <= 12 visible interactive controls inside LibraryPage on 120x34.
            page._loaded(library_data.read_library())
            await pilot.pause(0.05)
            controls = [
                w
                for w in page.query("Button, Input, Select, Checkbox")
                if w.display and w.region.width > 0 and w.region.height > 0
            ]
            assert len(controls) <= 12, [(w.id, type(w).__name__) for w in controls]

        # 2. Dashboard page-switch to F3 focuses #library-table so j/k browse immediately,
        # and verifies zero clipping across themes and sizes (50x20, 80x24, 120x34).
        app = dashboard.Dashboard(Engine(), MonitorSnapshot("", 2.0, []), sampling=False)
        async with app.run_test(size=(120, 34)) as pilot:
            await pilot.pause()
            await pilot.press("f3")
            await pilot.pause(0.25)
            page = app.query_one(LibraryPage)
            assert app.page == 3
            assert app.focused is page.query_one("#library-table", DataTable)
            assert page._current is not None and page._current.thread == second_main
            await pilot.press("j")
            await pilot.pause(0.05)
            assert page._current is not None and page._current.thread == MAIN
            await pilot.press("k")
            await pilot.pause(0.05)
            assert page._current is not None and page._current.thread == second_main

            await pilot.press("f2")
            await pilot.pause(0.1)
            assert app.page == 2
            await pilot.press("f3")
            await pilot.pause(0.15)
            assert app.page == 3
            assert app.focused is page.query_one("#library-table", DataTable)

            for theme_name in ("codexdeck-blue", "textual-light", "terminal-ansi"):
                app.theme = theme_name
                for width, height in ((50, 20), (80, 24), (120, 34)):
                    await pilot.resize_terminal(width, height)
                    await pilot.pause(0.05)
                    for w in page.query("Button, Input, Select, Checkbox"):
                        if w.display and w.region.width > 0 and w.region.height > 0:
                            assert w.region.right <= width, f"{w.id} clipped at {width}x{height} ({theme_name})"
                            assert w.region.bottom <= height, f"{w.id} clipped at {width}x{height} ({theme_name})"
            app.screen.add_class("monochrome")
            await pilot.pause(0.05)
            assert page.query_one("#library-table", DataTable).region.height >= 4

    asyncio.run(check())


def test_f3_visual_polish_gutter_buttons_and_rich_detail(tmp_path, monkeypatch):
    from rich.text import Text
    from textual.color import Color

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / ".codex"))
    monkeypatch.setattr(tasks, "AUTO_DIR", tmp_path / "auto")
    (root,) = library(tmp_path, 1)

    async def check():
        app = LibraryHarness()
        async with app.run_test(size=(120, 34)) as pilot:
            page = app.query_one(LibraryPage)
            page._loaded(library_data.read_library())
            await pilot.pause(0.25)

            # F3-1: 1-column gutter between #library-list and #library-inspector in wide mode.
            list_box = page.query_one("#library-list")
            insp_box = page.query_one("#library-inspector")
            assert insp_box.region.x - list_box.region.right == 1

            # F3-3: padding: 0 1 in normal/wide mode, padding: 0 below 64 cols.
            refresh_btn = page.query_one("#library-refresh", Button)
            assert refresh_btn.styles.padding.left == 1
            assert refresh_btn.styles.padding.right == 1

            # F3-2: status line hidden when idle, visible on message / error.
            status = page.query_one("#library-status", Static)
            assert not status.display
            page._status("boom", error=True)
            await pilot.pause(0.05)
            assert status.display and status.has_class("is-error")
            page._status("")
            await pilot.pause(0.05)
            assert not status.display and not status.has_class("is-error")

            # F3-4: rich metadata styling, health icons & muted paths, resume box styling.
            summary = "\n".join([
                "Demo session",
                MAIN,
                "alt · 旧索引路径 /old/path/rollout.jsonl, 归档状态不一致",
                "bad · 缺失 SQLite 索引",
                "",
                "正文 /live/rollout.jsonl · 1.2 MB",
                "父会话 无",
                "Goal .codex · complete · ship it",
                "索引一致 Home 1 个",
            ])
            colors = page._table_colors()
            detail_text = page._format_detail(summary, "建议：预览可见性对齐")
            assert isinstance(detail_text, Text)
            plain = detail_text.plain
            assert "正文 /live/rollout.jsonl · 1.2 MB" in plain

            def has_span(text_obj: Text, style: str, needle: str) -> bool:
                return any(
                    span.style == style and text_obj.plain[span.start : span.end] == needle
                    for span in text_obj.spans
                )

            assert has_span(detail_text, colors["muted"], "正文 ")
            assert has_span(detail_text, colors["muted"], "无")
            assert has_span(detail_text, colors["muted"], "/old/path/rollout.jsonl")
            assert has_span(detail_text, colors["success"], "complete")
            assert has_span(detail_text, f"bold {colors['success']}", "1")

            health_text = page._format_health(".codex\n", summary)
            hplain = health_text.plain
            assert "✓ .codex" in hplain
            assert "⚠ alt · 旧索引路径 /old/path/rollout.jsonl" in hplain
            assert "✗ bad · 缺失 SQLite 索引" in hplain
            assert has_span(health_text, f"bold {colors['success']}", "✓ ")
            assert has_span(health_text, f"bold {colors['warning']}", "⚠ ")
            assert has_span(health_text, f"bold {colors['error']}", "✗ ")
            assert has_span(health_text, colors["muted"], "/old/path/rollout.jsonl")

            # Health toggle enabled when only drifted/missing Homes exist (no healthy Homes).
            page._detail_summary = summary
            page._detail_healthy = ""
            page._render_detail_body()
            assert not page.query_one("#library-health-toggle", Button).disabled

            # Resume snippet box styling.
            resume_node = page.query_one("#library-resume", Static)
            resume_node.update(Text("codex-auto resume " + MAIN))
            resume_node.display = True
            await pilot.pause(0.05)
            css_vars = app.get_css_variables()
            assert resume_node.styles.padding.left == 1
            assert resume_node.styles.padding.right == 1
            assert resume_node.styles.background == Color.parse(css_vars["panel"])
            assert resume_node.styles.color == Color.parse(css_vars["primary"])

            # Compact & ultra-narrow button padding fallback (< 64 cols).
            await pilot.resize_terminal(80, 24)
            await pilot.pause(0.05)
            assert page.has_class("library-compact")
            assert not page.has_class("library-ultra-narrow")
            assert list_box.styles.margin.right == 0
            assert refresh_btn.styles.padding.left == 1

            await pilot.resize_terminal(50, 20)
            await pilot.pause(0.05)
            assert page.has_class("library-ultra-narrow")
            assert refresh_btn.styles.padding.left == 0
            assert refresh_btn.styles.padding.right == 0

            # Also verify 64 cols keeps padding: 0 1 cleanly without clipping.
            await pilot.resize_terminal(64, 24)
            await pilot.pause(0.05)
            assert not page.has_class("library-ultra-narrow")
            assert refresh_btn.styles.padding.left == 1
            for w in page.query("Button, Input, Select, Checkbox"):
                if w.display and w.region.width > 0 and w.region.height > 0:
                    assert w.region.right <= 64, f"{w.id} clipped at 64x24"

    asyncio.run(check())
