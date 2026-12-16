import asyncio

import pytest
from test_library import LibraryHarness
from test_maintenance import MaintenanceHarness
from textual.widgets import Button, Static

from codexdeck_management import maintenance as ui
from codexdeck_management import tasks
from codexdeck_management.library import OPERATIONS, LibraryPage, _category_options
from codexdeck_management.maintenance_guidance import next_steps, result_heading
from codexdeck_management.page_help import CATEGORIES
from codexdeck_management.panel_common import ChoiceDialog


def plan(count=0):
    return {
        "step": {"op": "delete", "subagents": False}, "scope": [], "issues": [],
        "estimate": {"target_count": count, "files": count, "bytes": 0},
        "details": {"targets": [], "skipped_shared": {
            "parent": "仍有未获批准或受保护的子会话，无法安全级联删除",
            "fork": "仍有保留的 fork 会话依赖它",
        }},
    }


def test_guidance_precedes_details_and_keeps_unsafe_actions_locked():
    async def exercise():
        app = MaintenanceHarness()
        async with app.run_test(size=(50, 20)) as pilot:
            item = plan()
            app.push_screen(ui.PlanScreen([item], "abcdef"))
            await pilot.pause()
            text = str(app.screen.query_one("#plan-next", Static).content)
            assert "含子代理" in text and "选项" in text and "依赖分支" in text
            assert app.screen.query_one("#plan-apply", Button).disabled
            assert not app.screen.query("#plan-phrase")
            await pilot.press("escape")
            item = plan(1)
            item["issues"] = ["存在客户端 PID 456"]
            app.push_screen(ui.PlanScreen([item], "abcdef"))
            await pilot.pause()
            text = str(app.screen.query_one("#plan-next", Static).content)
            assert "F4" in text and "跳过项" in text
            assert app.screen.query_one("#plan-apply", Button).disabled
            assert app.screen.query_one("#plan-phrase").disabled
            item["step"]["subagents"] = True
            assert "勾选「含子代理」" not in " ".join(next_steps([item], "zh"))

    asyncio.run(exercise())


def test_execution_result_dialog_and_partial_status(tmp_path, monkeypatch):
    monkeypatch.setattr(tasks, "AUTO_DIR", tmp_path)
    item = plan(1)
    rows = [{"op": "delete", "state": "已完成", "result": {"deleted": 1}}]
    assert result_heading(rows, [item], "zh")[1] == "warning"
    rows[0]["state"] = "部分完成或失败"
    assert result_heading(rows, [item], "en")[1] == "error"
    rows[0]["state"] = "已完成"
    item["details"]["skipped_shared"].clear()
    calls = []

    def request(mode, data, **kwargs):
        calls.append(mode)
        return [item] if mode == "preview" else rows

    monkeypatch.setattr(ui.backend, "request", request)

    async def exercise():
        app = LibraryHarness()
        async with app.run_test() as pilot:
            page = app.query_one(LibraryPage)
            ui.present_plans(page, [item["step"]], page._status)
            for screen in (ui.PlanScreen, ChoiceDialog):
                for _ in range(40):
                    await pilot.pause(.025)
                    if isinstance(app.screen, screen) and app.screen.is_mounted:
                        break
                assert isinstance(app.screen, screen)
                if screen is ui.PlanScreen:
                    assert calls == ["preview"]
                    await pilot.pause()
                    await pilot.click("#plan-apply")
            assert calls == ["preview", "execute"]
            assert app.screen.title_text == "清理完成"
            assert "1" in app.screen.explanation
            await pilot.press("escape")
            assert not isinstance(app.screen, ChoiceDialog)

    asyncio.run(exercise())


@pytest.mark.parametrize("harness,selector,operations", [
    (LibraryHarness, "#library-guide", OPERATIONS),
    (MaintenanceHarness, "#maintenance-guide", ui.SINGLE_TOOLS),
])
def test_page_walkthrough_lists_all_operations(harness, selector, operations):
    async def exercise():
        app = harness()
        async with app.run_test(size=(50, 20)) as pilot:
            for lang in ("zh", "en"):
                app.language = lang
                app.query_one(LibraryPage if harness == LibraryHarness else ui.MaintenancePage).apply_language(lang)
                await pilot.pause()
                await pilot.click(selector)
                await pilot.pause()
                assert isinstance(app.screen, ChoiceDialog)
                body = app.screen.query_one(".quota-dialog-body")
                assert body.scroll_y == 0 and body.max_scroll_y > 0
                await pilot.press("end")
                await pilot.pause(.2)
                assert body.scroll_y > 0
                for op in operations:
                    assert ui.op_label(op, lang) in app.screen.explanation
                    assert ui.op_description(op, lang)
                if harness == LibraryHarness:
                    assert set(CATEGORIES) == {key for _, key in _category_options(lang)}
                    expected_btn = "Index Status" if lang == "en" else "索引状态"
                    assert expected_btn in app.screen.explanation
                    assert "o" in app.screen.explanation
                await pilot.press("escape")

    asyncio.run(exercise())
