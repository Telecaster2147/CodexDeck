import asyncio
from dataclasses import replace

import pytest
from test_library import LibraryHarness
from test_sessions import CHILD, MAIN, library
from textual.color import Color
from textual.widgets import Checkbox, Select

from codexdeck_management import library as ui
from codexdeck_management import library_data


@pytest.mark.parametrize("operation", ["prune-subagents", "repair-spawn-index"])
def test_tree_preview_requires_local_root(tmp_path, monkeypatch, operation):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / ".codex"))
    first, second = library(tmp_path, 2)
    (second / "sessions").symlink_to(first / "sessions")
    data = library_data.read_library()
    root = next(entry for entry in data.entries if entry.thread == MAIN)
    child = next(entry for entry in data.entries if entry.thread == CHILD)
    requests = []
    monkeypatch.setattr(ui, "present_plans", lambda _w, steps, *_a, **_kw: requests.extend(steps))

    async def check():
        app = LibraryHarness()
        async with app.run_test() as pilot:
            page = app.query_one(ui.LibraryPage)
            page._library = data
            page._draw()
            page.query_one("#library-action", Select).value = operation
            await pilot.pause()
            for entry in (None, replace(child, copies={}), child):
                page._current = entry
                page._visible = {child.key: entry} if entry else {}
                if entry is child:
                    without_root = [item for item in data.entries if item != root]
                    page._library = replace(data, entries=without_root)
                page._preview()
                assert not requests

            page._library = data
            page._current = child
            page._visible = {child.key: child}
            page._preview()
            assert requests.pop()["thread"] == MAIN
            page.query_one("#library-home", Select).set_options([("Other", str(second))])
            page.query_one("#library-home", Select).value = str(second)
            page._preview()
            assert not requests
            page.query_one("#library-this-tree", Checkbox).value = False
            page._preview()
            assert requests.pop() == {"op": operation, "home": str(second), "all": True}

    asyncio.run(check())


def test_library_action_explains_what_selection_controls(tmp_path, monkeypatch):
    from textual.widgets import Static

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / ".codex"))
    root, _ = library(tmp_path, 2)
    requests = []
    monkeypatch.setattr(ui, "present_plans", lambda _, steps, *a, **kw: requests.extend(steps))

    async def check():
        app = LibraryHarness()
        async with app.run_test(size=(50, 20)) as pilot:
            page = app.query_one(ui.LibraryPage)
            page._loaded(library_data.read_library())
            action = page.query_one("#library-action", Select)
            hint = page.query_one("#library-action-hint", Static)
            action.value = "prune"
            await pilot.pause()
            screen = "\n".join(line.text for line in app.screen._compositor.render_strips())
            assert "codex-s prune -e" in screen and "不按筛选或勾选" in screen
            assert "删除自动评审、旁聊、已归档会话、缺文件记录" in screen
            assert hint.region.height == 2
            page._preview()
            assert requests.pop() == {"op": "prune", "home": None}
            page.query_one("#library-home", Select).value = str(root)
            await pilot.pause()
            assert "共享副本" in str(hint.content) and "codex-s prune -e" not in str(hint.content)
            yellow = Color.parse(app.get_css_variables()["warning"])
            for op in ui.OPERATIONS:
                action.value = op
                await pilot.pause()
                assert str(hint.content).splitlines()[-1]
                assert hint.styles.color == yellow, op
                assert page.query_one("#library-subagents").display == (op == "delete")
                assert page.query_one("#library-history").display == (op in {"sync", "align"})
            assert "当前行" in str(hint.content)
            action.value = "prune-subagents"
            await pilot.pause()
            assert "仅所选主会话树" in str(hint.content)
            page.query_one("#library-this-tree", Checkbox).value = False
            await pilot.pause()
            assert "全部主会话树" in str(hint.content)
            page.apply_language("en")
            assert "All trees" in str(hint.content)
            action.value = "prune"
            await pilot.pause()
            assert "archives" in str(hint.content)

    asyncio.run(check())
