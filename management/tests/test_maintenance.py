import asyncio
import fcntl
import json
import os
import sqlite3
from pathlib import Path

import pytest
from test_sessions import MAIN, OLD, library
from textual.app import App, ComposeResult
from textual.widgets import Button, Checkbox, Input, Select, Static

from codexdeck_management import clean, sessions, tasks
from codexdeck_management import maintenance_backend as backend
from codexdeck_management.maintenance import MaintenancePage, PlanScreen
from codexdeck_management.session import guards as sessions_guards
from codexdeck_management.session import scope as sessions_scope


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    codex = tmp_path / ".codex"
    auto = tmp_path / "auto"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CODEX_AUTO_DIR", str(auto))
    monkeypatch.setenv("CODEX_HOME", str(codex))
    monkeypatch.setenv("CODEX_APP_SERVER_EXECUTABLE", "/bin/false")
    monkeypatch.delenv("CODEX_SQLITE_HOME", raising=False)
    monkeypatch.setattr(sessions_scope, "scan_codex_homes", lambda homes: {home: [] for home in homes})
    monkeypatch.setattr(sessions_guards, "quota_lock_path", lambda: auto / "home-wake.lock")
    monkeypatch.setattr(tasks, "AUTO_DIR", auto)
    return library(tmp_path, 2)


def test_shared_prune_rechecks_target_and_reads_back(sandbox):
    first, second = sandbox
    assert sessions.main(["sync", "-e"]) == 0
    step = [{"op": "prune-archived", "home": str(second)}]
    plans = backend.preview(step)
    assert not plans[0]["issues"]
    assert set(plans[0]["scope"]) == {str(first), str(second)}
    assert plans[0]["estimate"]["files"] == 1
    old = next((first / "archived_sessions").glob("*.jsonl"))
    changed = old.with_suffix(".replaced")
    changed.write_bytes(old.read_bytes())
    changed.replace(old)
    with pytest.raises(RuntimeError, match="已变化"):
        backend.execute(plans)
    assert old.is_file()
    status = backend.execute(backend.preview(step))
    assert status[0]["state"] == "已完成"
    assert not old.exists()
    for path in sandbox:
        with sqlite3.connect(path / "state_5.sqlite") as db:
            assert not db.execute("SELECT id FROM threads WHERE id=?", (OLD,)).fetchone()
    journal = backend.last_run()
    assert journal == {"steps": [{"op": "prune-archived", "state": "已完成"}]}


def test_quota_lock_reports_blocker_without_starting(sandbox):
    lockfile = sessions_guards.quota_lock_path()
    lockfile.parent.mkdir()
    with lockfile.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        plan = backend.preview([{"op": "vacuum"}])
        assert "正在查询" in plan[0]["issues"][0]
        with pytest.raises(RuntimeError, match="正在查询"):
            backend.execute(plan)
    assert backend.last_run() is None


def test_combination_stops_after_clean_when_client_opens(sandbox, monkeypatch):
    busy = False
    inspection = clean.CleanupPlan(
        tuple(sandbox), {}, {}, [],
        {"homes": [str(path) for path in sandbox], "targets": [], "blockers": []}, "fixed",
    )

    def stop(*_args, **_kwargs):
        nonlocal busy
        busy = True
        return 0

    monkeypatch.setattr(clean, "inspect_cleanup", lambda *_: inspection)
    monkeypatch.setattr(clean, "execute_cleanup", stop)
    monkeypatch.setattr(sessions_scope, "scan_codex_homes",
                        lambda homes: {home: [(55, "client")] if busy else [] for home in homes})
    plans = backend.preview([{"op": "clean"}, {"op": "sync"}, {"op": "align"}])
    assert all(not plan["issues"] for plan in plans)
    result = backend.execute(plans)
    assert [row["state"] for row in result] == ["已完成", "已阻塞", "未执行"]
    assert not (sandbox[1] / "sessions").is_symlink()


def test_combination_sync_align_vacuum_round_trip(sandbox):
    first, second = sandbox
    plans = backend.preview([{"op": "sync"}, {"op": "align"}, {"op": "vacuum"}])
    assert all(not plan["issues"] for plan in plans), plans
    result = backend.execute(json.loads(json.dumps(plans)))
    assert [row["state"] for row in result] == ["已完成"] * 3, result
    assert (second / "sessions").samefile(first / "sessions")
    with sqlite3.connect(second / "state_5.sqlite") as db:
        assert db.execute("SELECT name FROM threads WHERE id=?", (MAIN,)).fetchone() == ("demo",)


def test_cli_vacuum_preview_is_read_only(sandbox, capsys):
    home = sandbox[0]
    db_path = home / "state_5.sqlite"
    with sqlite3.connect(db_path) as db:
        db.execute("CREATE TABLE padding(blob)")
        db.execute("INSERT INTO padding VALUES(zeroblob(65536))")
        db.execute("DELETE FROM padding")
    before = db_path.read_bytes()
    assert sessions.main(["--codex-home", str(home), "vacuum", "--json"]) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["targets"][0]["estimated_reclaim"] >= 65536
    assert before == db_path.read_bytes()
    safe = Path(os.environ["HOME"])
    assert not (safe / ".local" / "state").exists()


class MaintenanceHarness(App):
    CSS_PATH = [
        Path(backend.__file__).with_name("config_panel.tcss"),
        Path(backend.__file__).with_name("maintenance.tcss"),
    ]

    def compose(self) -> ComposeResult:
        yield MaintenancePage()


def test_maintenance_keyboard_blocked_and_scoped_preview(sandbox, monkeypatch):
    requests = []
    first, second = sandbox

    def request(mode, data, **_kwargs):
        requests.append((mode, data))
        step = data[0]
        blocked = not step.get("home")
        targets = [] if blocked else [{"pid": 52, "ppid": 1, "client": "codex", "home": str(second), "reason": "空闲"}]
        return [{"step": step, "scope": [str(first), str(second)] if blocked else [str(second)],
                 "issues": ["PID 51 · 有活跃客户端"] if blocked else [],
                 "details": {"targets": targets, "blockers": []}, "token": "reviewed"}]

    monkeypatch.setattr(backend, "request", request)

    async def check():
        app = MaintenanceHarness()
        async with app.run_test(size=(80, 28)) as pilot:
            app.query_one(MaintenancePage).refresh_page()
            await pilot.pause(.15)
            app.query_one("#maint-preview-clean", Button).focus()
            await pilot.press("enter")
            await pilot.pause(.15)
            assert isinstance(app.screen, PlanScreen)
            assert app.screen.query_one("#plan-apply", Button).disabled
            await pilot.press("escape")
            app.query_one("#maintenance-home", Select).value = str(second)
            app.query_one("#maintenance-step-clean", Checkbox).value = True
            app.query_one("#maintenance-step-sync", Checkbox).value = False
            app.query_one("#maintenance-step-align", Checkbox).value = False
            await pilot.pause()
            combine = app.query_one("#maintenance-combine", Button)
            assert not combine.disabled
            assert "(1)" in str(combine.label)
            combine.focus()
            await pilot.press("enter")
            await pilot.pause(.15)
            assert isinstance(app.screen, PlanScreen)
            assert not app.screen.query_one("#plan-apply", Button).disabled
            assert app.screen.plans[0]["scope"] == [str(second)]
            assert [mode for mode, _ in requests] == ["preview", "preview"]

    asyncio.run(check())


def test_delete_dialog_requires_exact_phrase():
    async def check():
        app = MaintenanceHarness()
        async with app.run_test(size=(80, 24)) as pilot:
            plan = {"step": {"op": "delete"}, "scope": [], "issues": [], "details": None}
            app.push_screen(PlanScreen([plan], "12abc345"))
            await pilot.pause()
            confirm = app.screen.query_one("#plan-apply", Button)
            assert confirm.disabled
            app.screen.query_one("#plan-phrase", Input).value = "12abc346"
            await pilot.pause()
            assert confirm.disabled
            app.screen.query_one("#plan-phrase", Input).value = "12abc345"
            await pilot.pause()
            assert not confirm.disabled

    asyncio.run(check())


def test_combination_supports_a_selected_home(sandbox):
    first, second = sandbox
    kinds = ("sync", "align", "vacuum")
    plans = backend.preview([{"op": op, "home": str(second)} for op in kinds])
    assert set(plans[1]["scope"]) == {str(first), str(second)}
    result = backend.execute(json.loads(json.dumps(plans)))
    assert [row["state"] for row in result] == ["已完成"] * 3, result


def test_subprocess_streams_progress_before_finish(tmp_path, monkeypatch):
    import sys
    from time import monotonic

    executable = tmp_path / "progress-fixture"
    executable.write_text(f"""#!{sys.executable}
import json
import sys
import time
sys.stdin.read()
print("running", file=sys.stderr, flush=True)
time.sleep(0.40)
print(json.dumps([1]))
""")
    executable.chmod(0o700)
    monkeypatch.setattr(backend.sys, "executable", str(executable))
    ticks = []
    assert backend.request("execute", [], progress=lambda _line: ticks.append(monotonic())) == [1]
    assert monotonic() - ticks[0] >= 0.2


def test_maintenance_wide_and_narrow_responsive_layout():
    async def check():
        for width, height in ((120, 34), (100, 30)):
            app = MaintenanceHarness()
            async with app.run_test(size=(width, height)) as pilot:
                await pilot.pause()
                page = app.query_one(MaintenancePage)
                assert not page.has_class("narrow")
                assert not page.query("#maintenance-guide")
                assert not page.query("#maintenance-env-card")
                assert not page.query("#maintenance-integrations")
                assert not page.query("#maintenance-single")
                left = page.query_one("#maintenance-left")
                right = page.query_one("#maintenance-right")
                assert left.region.x < right.region.x
                for widget_id in (
                    "#maintenance-home", "#maintenance-rescan", "#maint-prune-mode",
                    "#maint-history-stats", "#maint-full-history",
                    "#maintenance-preview", "#maintenance-combine",
                    "#maintenance-step-guide-title", "#maintenance-status",
                ):
                    region = page.query_one(widget_id).region
                    assert region.width > 0 and region.right <= width

        for width, height in ((80, 24), (50, 20)):
            app_narrow = MaintenanceHarness()
            async with app_narrow.run_test(size=(width, height)) as pilot:
                await pilot.pause()
                page = app_narrow.query_one(MaintenancePage)
                assert page.has_class("narrow")
                left = page.query_one("#maintenance-left")
                right = page.query_one("#maintenance-right")
                assert right.region.y >= left.region.y + left.region.height
                for widget_id in (
                    "#maintenance-home", "#maintenance-rescan", "#maint-prune-mode",
                    "#maint-history-stats", "#maint-preview-prune-history",
                    "#maintenance-preview", "#maintenance-combine",
                ):
                    region = page.query_one(widget_id).region
                    assert region.width > 0 and region.right <= width

    asyncio.run(check())


def test_maintenance_bilingual_hooks_and_step_guidance():
    async def check():
        app = MaintenanceHarness()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            page = app.query_one(MaintenancePage)
            page.query_one("#maintenance-step-vacuum", Checkbox).value = True
            page.apply_language("en")
            await pilot.pause()
            assert str(page.query_one("#maintenance-scope-title", Static).content) == "Scope"
            assert str(page.query_one("#maintenance-combo-title", Static).content) == "Maintenance Task List"
            assert str(page.query_one("#maintenance-step-guide-title", Static).content) == "Current Step & Safety"
            assert str(page.query_one("#maintenance-home").query_one("SelectCurrent").query_one("#label").content) == "All Homes"
            assert page.query_one("#maintenance-step-vacuum", Checkbox).value is True
            assert "(1)" in str(page.query_one("#maintenance-combine", Button).label)

            page.query_one("#maint-preview-dedup-installs", Button).focus()
            await pilot.pause()
            assert "Hardlink duplicate Codex installs" in str(
                page.query_one("#maintenance-step-guide-body", Static).content
            )
            page.query_one("#maint-preview-prune-history", Button).focus()
            await pilot.pause()
            assert "never deletes chats" in str(
                page.query_one("#maintenance-step-guide-body", Static).content
            )
            hints = page.footer_hints("en")
            assert any(key == "p" for key, _, _ in hints)
            assert any(key == "c" for key, _, _ in hints)
            cmds = page.palette_commands("en")
            assert len(cmds) == 4
            assert any(cb == page.action_open_config_sync for _, _, cb in cmds)

            page.apply_language("zh")
            await pilot.pause()
            assert str(page.query_one("#maintenance-scope-title", Static).content) == "目标范围"
            assert str(page.query_one("#maintenance-step-guide-title", Static).content) == "当前步骤说明与安全边界"
            assert str(page.query_one("#maintenance-home").query_one("SelectCurrent").query_one("#label").content) == "全部 Home"
            assert "绝不删聊天记录" in str(page.query_one("#maintenance-step-guide-body", Static).content)
            page.query_one("#maint-preview-dedup-installs", Button).focus()
            await pilot.pause()
            assert "硬链接" in str(page.query_one("#maintenance-step-guide-body", Static).content)

    asyncio.run(check())


def test_planscreen_structured_sections_and_prune_empty_readonly():
    async def check():
        app = MaintenanceHarness()
        async with app.run_test(size=(100, 30)) as pilot:
            # 1. Blocked plan shows red blocker callout and disables Apply
            blocked_plan = {
                "step": {"op": "clean"},
                "scope": ["/tmp/h1"],
                "issues": ["PID 77 · 活跃客户端正在运行"],
                "details": {"targets": [], "blockers": []},
                "cli": "codex-clean --dry-run --json",
            }
            app.push_screen(PlanScreen([blocked_plan], ""))
            await pilot.pause()
            assert app.screen.blocked
            assert app.screen.query_one("#plan-apply", Button).disabled
            assert "[受阻]" in str(app.screen.query_one("#plan-badge", Static).content)
            assert "PID 77" in str(app.screen.query_one(".plan-blocker-item", Static).content)
            assert "$ codex-clean --dry-run --json" in str(app.screen.query_one(".plan-cli", Static).content)
            await pilot.press("escape")
            await pilot.pause()

            # 2. prune-empty with 0 targets shows no-action badge, disables Apply, and shows protected 24h notice
            empty_plan = {
                "step": {"op": "prune-empty"},
                "scope": ["/tmp/h1"],
                "issues": [],
                "estimate": {"target_count": 0, "files": 0, "bytes": 0},
                "details": {"targets": [], "protected": {"empty_recent_24h": 2}},
                "cli": "codex-s prune-empty -e",
                "cli_preview": "codex-s prune-empty",
            }
            app.push_screen(PlanScreen([empty_plan], ""))
            await pilot.pause()
            assert app.screen.readonly
            assert app.screen.no_targets
            assert app.screen.query_one("#plan-apply", Button).disabled
            assert "[无需执行]" in str(app.screen.query_one("#plan-badge", Static).content)
            cli_text = str(app.screen.query_one(".plan-cli", Static).content)
            assert "预览命令: $ codex-s prune-empty" in cli_text
            assert "执行命令: $ codex-s prune-empty -e" in cli_text
            protected_text = "\n".join(
                str(node.content) for node in app.screen.query(".plan-protected-item")
            )
            assert "24" in protected_text
            await pilot.press("escape")
            await pilot.pause()

            # 3. delete phrase input unlocks visual badge and Apply button
            del_plan = {"step": {"op": "delete"}, "scope": ["/tmp/h1"], "issues": [], "details": None}
            app.push_screen(PlanScreen([del_plan], "12abc345"))
            await pilot.pause()
            state_badge = app.screen.query_one("#plan-phrase-state", Static)
            assert not state_badge.has_class("unlocked")
            app.screen.query_one("#plan-phrase", Input).value = "12abc345"
            await pilot.pause()
            assert state_badge.has_class("unlocked")
            assert not app.screen.query_one("#plan-apply", Button).disabled

    asyncio.run(check())


def test_single_tools_and_integration_detection_are_scoped_to_codex(monkeypatch):
    from codexdeck_management.maintenance import SINGLE_TOOLS

    assert set(SINGLE_TOOLS) == {
        "clean", "sync", "align", "vacuum", "prune", "dedup-installs",
        "history-stats", "prune-history", "restore-history", "recover",
        "prune-reviews", "prune-sidechats", "prune-archived", "prune-ghosts",
    }
    probes = []
    monkeypatch.setattr(backend.shutil, "which", lambda name: probes.append(name))
    assert backend.integrations() == "未检测到编辑器命令"
    assert probes == ["code", "codium", "cursor"]
    with pytest.raises(ValueError, match="未知操作"):
        backend.command({"op": "instances", "mode": "prune"})


def test_default_prune_and_targeted_categories_are_single_only(sandbox, monkeypatch):
    from codexdeck_management import maintenance

    requests = []
    monkeypatch.setattr(maintenance, "present_plans", lambda _, steps, *a, **kw: requests.extend(steps))

    async def check():
        app = MaintenanceHarness()
        async with app.run_test(size=(100, 30)) as pilot:
            page = app.query_one(MaintenancePage)
            select = page.query_one("#maint-prune-mode", Select)
            select.focus()
            await pilot.pause()
            assert "prune" not in backend.COMBINATION
            assert not page.query("#maintenance-step-prune")
            guide_body = str(page.query_one("#maintenance-step-guide-body", Static).content)
            guide_cli = str(page.query_one("#maintenance-step-guide-cli", Static).content)
            assert "codex-s prune -e" in guide_cli
            assert "删除自动评审、旁聊、已归档会话、缺文件记录" in guide_body
            page.action_preview_single()
            assert requests == [{"op": "prune", "home": None}]
            assert backend.command(requests[0]) == ["prune", "--json"]
            plan = backend.preview(requests)[0]
            assert "缺文件记录" in maintenance.describe(plan)
            assert "codex-s prune -e" in maintenance._format_step_detail(plan, "zh").plain
            assert "archives" in maintenance.describe(plan, "en")

            # Targeted category cleanup (e.g., prune-reviews) is selectable
            select.value = "prune-reviews"
            await pilot.pause()
            page.action_preview_single()
            assert requests[-1] == {"op": "prune-reviews", "home": None}

            home = page.query_one("#maintenance-home", Select)
            home.set_options([("local", str(sandbox[0]))])
            home.value = str(sandbox[0])
            select.value = "prune"
            await pilot.pause()
            hint = str(page.query_one("#maintenance-step-guide-body", Static).content)
            assert "共享副本" in hint
            page.action_preview_single()
            assert requests[-1]["home"] == str(sandbox[0])

    asyncio.run(check())


@pytest.mark.parametrize("lang,noop_badge,ro_badge,cli_preview_label,cli_exec_label", [
    ("zh", "[无需执行]", "[只读预览]", "预览命令", "执行命令"),
    ("en", "[NO ACTION]", "[READ-ONLY]", "Preview CLI", "Execute CLI"),
])
def test_planscreen_disables_apply_for_zero_targets_and_distinguishes_readonly(
    lang, noop_badge, ro_badge, cli_preview_label, cli_exec_label,
):
    zero_plans = [
        {"step": {"op": "clean"}, "scope": ["/tmp/h1"], "issues": [],
         "details": {"targets": [], "blockers": []},
         "cli": "codex-clean -e", "cli_preview": "codex-clean"},
        {"step": {"op": "dedup-installs"}, "scope": ["/tmp/h1"], "issues": [],
         "details": {"targets": [], "versions": [], "estimated_reclaim": 0},
         "cli": "codex-a dedup-installs -e", "cli_preview": "codex-a dedup-installs"},
        {"step": {"op": "vacuum"}, "scope": ["/tmp/h1"], "issues": [],
         "details": {"targets": []},
         "cli": "codex-s vacuum --all-homes -e", "cli_preview": "codex-s vacuum --all-homes"},
        {"step": {"op": "align"}, "scope": ["/tmp/h1"], "issues": [],
         "details": {"codex_home": "/tmp/h1", "missing_indexes": 0, "thread_names_pending": 0,
                     "rollout_locations": 0, "goals": 0, "total_pending_fixes": 0},
         "cli": "codex-s align -e", "cli_preview": "codex-s align"},
        {"step": {"op": "repair-spawn-index"}, "scope": ["/tmp/h1"], "issues": [],
         "details": [{"codex_home": "/tmp/h1", "rows": 0, "edges": 0, "history": 0, "conflicts": 0}],
         "cli": "codex-s repair-spawn-index --all -e", "cli_preview": "codex-s repair-spawn-index --all"},
    ]
    info_plan = {
        "step": {"op": "history-stats"}, "scope": ["/tmp/h1"], "issues": [],
        "details": {"homes": [], "threads": [], "item_bytes": 0},
        "cli": "codex-s history-stats",
    }

    async def check():
        app = MaintenanceHarness()
        async with app.run_test(size=(100, 30)) as pilot:
            for plan in zero_plans:
                screen = PlanScreen([plan], "", lang=lang)
                app.push_screen(screen)
                await pilot.pause()
                assert screen.no_targets
                assert screen.query_one("#plan-apply", Button).disabled
                assert noop_badge in str(screen.query_one("#plan-badge", Static).content)
                assert noop_badge in str(screen.query_one(".plan-step-title", Static).content)
                cli_text = str(screen.query_one(".plan-cli", Static).content)
                assert f"{cli_preview_label}: $ {plan['cli_preview']}" in cli_text
                assert f"{cli_exec_label}: $ {plan['cli']}" in cli_text
                await pilot.press("escape")
                await pilot.pause()

            screen = PlanScreen([info_plan], "", lang=lang)
            app.push_screen(screen)
            await pilot.pause()
            assert not screen.no_targets
            assert screen.readonly
            assert screen.query_one("#plan-apply", Button).disabled
            assert ro_badge in str(screen.query_one("#plan-badge", Static).content)
            await pilot.press("escape")

    asyncio.run(check())


def test_cli_commands_match_human_preview_and_execute_across_all_actions(sandbox):
    import shlex
    first, second = sandbox
    steps = [
        {"op": "clean"},
        {"op": "clean", "home": str(second)},
        {"op": "dedup-installs"},
        {"op": "dedup-installs", "home": str(second)},
        {"op": "sync"},
        {"op": "sync", "home": str(second), "history": True},
        {"op": "align"},
        {"op": "align", "home": str(second), "history": True},
        {"op": "vacuum"},
        {"op": "vacuum", "home": str(second)},
        {"op": "prune"},
        {"op": "prune-empty", "home": str(second), "targets": [MAIN]},
        {"op": "delete", "home": str(second), "targets": [MAIN], "allow_main": True, "subagents": True},
        {"op": "prune-subagents", "all": True},
        {"op": "repair-spawn-index", "home": str(second), "thread": MAIN},
        {"op": "recover"},
        {"op": "history-stats"},
        {"op": "prune-history", "home": str(second)},
        {"op": "restore-history", "home": str(second), "thread": MAIN},
    ]
    for step in steps:
        preview_cmd, execute_cmd = backend.cli_commands(step)
        assert "--json" not in preview_cmd
        if execute_cmd is not None:
            assert "--json" not in execute_cmd
        if step["op"] == "clean":
            assert preview_cmd.startswith("codex-clean") and "--dry-run" not in preview_cmd
            assert execute_cmd.startswith("codex-clean -e")
        elif step["op"] == "dedup-installs":
            home_args = ["--home", step["home"]] if step.get("home") else []
            assert shlex.split(preview_cmd) == ["codex-a", "dedup-installs", *home_args]
            assert shlex.split(execute_cmd) == ["codex-a", "dedup-installs", "-e", *home_args]
        elif step["op"] == "history-stats":
            assert preview_cmd == "codex-s history-stats"
            assert execute_cmd is None
        else:
            p_tokens = shlex.split(preview_cmd)
            e_tokens = shlex.split(execute_cmd)
            assert p_tokens[0] == "codex-s" and e_tokens[0] == "codex-s"
            assert not sessions.parse_command(p_tokens[1:]).execute
            assert sessions.parse_command(e_tokens[1:]).execute

    clean_plan = backend.preview([{"op": "clean"}])[0]
    assert clean_plan["cli_preview"] == "codex-clean"
    assert clean_plan["cli"] == "codex-clean -e"


def test_planscreen_english_badges_render_verbatim_and_sync_monochrome():
    async def check():
        app = MaintenanceHarness()
        async with app.run_test(size=(80, 24)) as pilot:
            app.default_screen.add_class("monochrome")
            blocked = {
                "step": {"op": "delete"},
                "scope": ["/fixture/h1"],
                "issues": ["PID 99 active client"],
                "details": {"targets": [], "protected": {"recent": 1}},
            }
            screen = PlanScreen([blocked], "abcd1234", lang="en")
            app.push_screen(screen)
            await pilot.pause()
            assert screen.has_class("monochrome")
            assert not screen.query("#plan-phrase-prompt")
            rendered = "\n".join(line.text for line in screen._compositor.render_strips())
            assert "[BLOCKED]" in rendered
            assert "[PROTECTED]" in rendered
            assert "[Locked]" in rendered
            await pilot.press("escape")
            await pilot.pause()

            ready = {
                "step": {"op": "delete"},
                "scope": ["/fixture/h1"],
                "issues": [],
                "details": {"targets": [{"id": "t1", "category": "main"}]},
            }
            screen = PlanScreen([ready], "abcd1234", lang="en")
            app.push_screen(screen)
            await pilot.pause()
            assert screen.query("#plan-phrase-prompt")
            rendered = "\n".join(line.text for line in screen._compositor.render_strips())
            assert "[CONFIRM ID]" in rendered
            assert "[READY]" in rendered
            assert "[Locked]" in rendered
            screen.query_one("#plan-phrase", Input).value = "abcd1234"
            await pilot.pause()
            rendered = "\n".join(line.text for line in screen._compositor.render_strips())
            assert "[Unlocked]" in rendered
            await pilot.press("escape")

    asyncio.run(check())


def test_maintenance_narrow_layout_notifications_and_status_language_switch(monkeypatch):
    async def check():
        notices: list[tuple[str, str]] = []
        app = MaintenanceHarness()
        app.language = "zh"
        orig_notify = app.notify

        def capture(message, *args, severity="information", **kwargs):
            notices.append((str(message), severity))
            return orig_notify(message, *args, severity=severity, **kwargs)

        monkeypatch.setattr(app, "notify", capture)
        async with app.run_test(size=(50, 20)) as pilot:
            await pilot.pause()
            page = app.query_one(MaintenancePage)
            assert page.has_class("narrow") and page.has_class("very-narrow")
            subtabs = page.query_one("#maintenance-subtabs")
            tab_config = page.query_one("#maint-tab-config", Button)
            assert tab_config.region.right <= subtabs.content_region.right
            prune_select = page.query_one("#maint-prune-mode", Select)
            prune_preview = page.query_one("#maint-preview-prune", Button)
            assert prune_select.region.width >= 36
            assert prune_preview.region.y > prune_select.region.y

            # Trigger validation error while #maintenance-summary-card is off-screen
            page.action_preview_combo()
            await pilot.pause()
            assert notices and notices[-1][1] == "warning"
            assert "勾选" in str(page.query_one("#maintenance-status", Static).content)

            # Language switch re-renders fixed status keys in the new language
            app.language = "en"
            page.apply_language("en")
            await pilot.pause()
            assert "Check at least one" in str(page.query_one("#maintenance-status", Static).content)

            # Execution rows also re-render when language changes
            page._record_rows([{"op": "clean", "state": "已完成", "result": {"deleted": 2}}])
            await pilot.pause()
            assert "Stop Idle Daemons" in str(page.query_one("#maintenance-status", Static).content)
            app.language = "zh"
            page.apply_language("zh")
            await pilot.pause()
            assert "停止空闲后台服务" in str(page.query_one("#maintenance-status", Static).content)

            # Pressing c inside restore-history input does NOT switch to Shared Config tab
            thread_input = page.query_one("#maintenance-history-thread", Input)
            thread_input.focus()
            await pilot.press("c")
            await pilot.pause()
            assert thread_input.value == "c"
            assert page.active_tab == "tools"
            assert app.screen is app.default_screen

    asyncio.run(check())


def test_full_history_suboption_only_active_with_sync_or_align(sandbox):
    primary, other = sandbox

    async def check():
        app = MaintenanceHarness()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            page = app.query_one(MaintenancePage)
            history_cb = page.query_one("#maint-full-history", Checkbox)
            combine_btn = page.query_one("#maintenance-combine", Button)

            # Combo defaults remain unchecked; full-history disabled & unchecked; combine disabled at 0
            for op in backend.COMBINATION:
                assert page.query_one(f"#maintenance-step-{op}", Checkbox).value is False
            assert history_cb.disabled is True and history_cb.value is False
            assert combine_btn.disabled is True and "(0)" in str(combine_btn.label)

            # Focusing unrelated tools keeps full-history disabled
            page.query_one("#maint-preview-clean", Button).focus()
            await pilot.pause()
            assert history_cb.disabled is True and history_cb.value is False

            # Checking sync enables full-history
            sync_cb = page.query_one("#maintenance-step-sync", Checkbox)
            sync_cb.value = True
            await pilot.pause()
            assert history_cb.disabled is False
            assert not combine_btn.disabled and "(1)" in str(combine_btn.label)
            history_cb.value = True
            await pilot.pause()
            assert history_cb.value is True

            # Unchecking sync and moving focus away auto-disables and unchecks full-history
            sync_cb.value = False
            page.query_one("#maint-preview-recover", Button).focus()
            await pilot.pause()
            assert history_cb.disabled is True and history_cb.value is False
            assert combine_btn.disabled is True and "(0)" in str(combine_btn.label)

            # Focusing align enables full-history even without checking align
            page.query_one("#maint-preview-align", Button).focus()
            await pilot.pause()
            assert history_cb.disabled is False
            history_cb.value = True
            await pilot.pause()

            # Moving focus to an unrelated task while align is unchecked resets full-history
            page.query_one("#maint-preview-clean", Button).focus()
            await pilot.pause()
            assert history_cb.disabled is True and history_cb.value is False

            # Main Home blocks sync and prevents full-history from staying enabled via sync alone
            home_select = page.query_one("#maintenance-home", Select)
            home_select.set_options([("All", ""), ("Main", str(primary)), ("Peer", str(other))])
            sync_cb.value = True
            await pilot.pause()
            history_cb.value = True
            home_select.value = str(primary)
            await pilot.pause()
            assert sync_cb.disabled is True
            assert history_cb.disabled is True and history_cb.value is False

    asyncio.run(check())


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_f4_compact_hints_row_alignment_and_rich_status(lang):
    from rich.text import Text

    from codexdeck_management.i18n import MAINT
    from codexdeck_management.views.maintenance_summary import status_renderable, status_text

    async def check():
        app = MaintenanceHarness()
        app.language = lang
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            page = app.query_one(MaintenancePage)
            # F4-1: #maintenance-combine fits in initial 120x30 viewport (including Dashboard chrome budget)
            combine = page.query_one("#maintenance-combine", Button)
            assert combine.region.bottom <= 27

            # F4-2: Checkable rows and single-step-only rows align labels at identical column offset
            clean_cb = page.query_one("#maintenance-step-clean")
            prune_sel = page.query_one("#maint-prune-mode")
            assert prune_sel.region.x - clean_cb.region.x == 3  # +1 SelectCurrent padding = 4
            for op in ("dedup-installs", "prune-history", "recover", "restore-history"):
                label_content = page.query_one(f"#maint-label-{op}", Static).content
                assert isinstance(label_content, Text)
                assert label_content.plain.startswith("·   ")
            thread_inp = page.query_one("#maintenance-history-thread")
            assert thread_inp.region.x - clean_cb.region.x == 4

            # F4-3: Step guide body uses styled Rich Text without duplicating task title
            guide_name = str(page.query_one("#maintenance-step-guide-name", Static).content)
            guide_body = page.query_one("#maintenance-step-guide-body", Static).content
            assert isinstance(guide_body, Text)
            assert guide_body.spans
            assert not guide_body.plain.startswith(guide_name)

            # F4-3: status_renderable() preserves plain content semantics with ✓ / ⚠ / ✗ spans
            rows = [
                {"op": "clean", "state": "已完成", "result": {"deleted": 2, "retained": ["/tmp/keep"]}},
                {"op": "sync", "state": "未执行"},
                {"op": "vacuum", "state": "部分完成或失败", "error": "WAL busy"},
            ]
            plain = status_text(rows, lang=lang)
            assert isinstance(plain, str)
            rich_out = status_renderable(rows, lang=lang)
            assert isinstance(rich_out, Text)
            assert rich_out.spans
            assert "✓ " in rich_out.plain
            assert "⚠ " in rich_out.plain
            assert "✗ " in rich_out.plain
            page._record_rows(rows)
            await pilot.pause()
            status_content = page.query_one("#maintenance-status", Static).content
            assert isinstance(status_content, Text) and status_content.spans
            page._status(MAINT[lang]["preview_ready"])
            preview = page.query_one("#maintenance-status", Static).content
            assert isinstance(preview, Text) and preview.style
            assert preview.plain == MAINT[lang]["preview_ready"]

    asyncio.run(check())
