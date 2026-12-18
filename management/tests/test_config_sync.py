import json
import tomllib

import pytest

from codex_auto import config_sync as sync
from codex_auto.homes import create_home, home_path
from codexdeck_management.homes import DefaultPlan, home_ref, set_default

SLOT = "tui.presets.1"
PRESETS = ("presets",)


@pytest.fixture
def homes(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CODEX_AUTO_DIR", raising=False)
    main = tmp_path / ".codex"
    sub = tmp_path / ".multicodex" / "alpha"
    main.mkdir()
    sub.mkdir(parents=True)
    for path in (main, sub):
        (path / "auth.json").write_text("private-" + path.name)
    return tmp_path / "state", main / "config.toml", sub / "config.toml"


def slot(text):
    return f'[tui.presets.1]\nlabel="test"\ninput="{text}"\n'


def get(path):
    return tomllib.loads(path.read_text()).get("tui", {}).get("presets", {}).get("1", {}).get("input")


def test_identical_home_configs_are_parsed_once_per_preview(homes, monkeypatch):
    from unittest.mock import Mock

    directory, main, sub = homes
    main.write_text(slot("one"))
    sub.write_text(slot("one"))
    read_fields = Mock(wraps=sync.extract)
    monkeypatch.setattr(sync, "extract", read_fields)
    plan = sync.preview(directory, PRESETS)
    assert read_fields.call_count == 1
    sub.write_text(slot("two"))
    with pytest.raises(ValueError, match="重新预览"):
        sync.apply(plan)
    assert read_fields.call_count == 3
    assert get(main) == "one" and get(sub) == "two"


def test_union_update_delete_and_reimport(homes):
    directory, main, sub = homes
    main.write_text('# main\nmodel="local"\n')
    sub.write_text(slot("preview prompt"))
    plan = sync.preview(directory, PRESETS)
    assert plan.sources == {SLOT: "alpha"}
    assert not directory.exists() and not get(main)
    assert "preview prompt" not in repr(plan)
    sync.apply(plan)
    assert get(main) == "preview prompt"
    assert "# main" in main.read_text()
    assert "preview prompt" not in (directory / "config-sync-baseline.json").read_text()
    assert not sync.preview(directory, PRESETS).baseline_changed
    main.write_text(slot("changed"))
    sync.apply(sync.preview(directory, PRESETS))
    assert get(sub) == "changed"
    sub.write_text("# slot removed\n")
    plan = sync.preview(directory, PRESETS)
    assert plan.changes == {".codex": {SLOT: None}}
    sync.apply(plan)
    assert not get(main)
    clone = sub.parent.parent / "imported"
    clone.mkdir()
    (clone / "config.toml").write_text(slot("changed"))
    sync.apply(sync.preview(directory, PRESETS))
    assert not get(clone / "config.toml")
    sub.write_text(slot("recreated"))
    sync.apply(sync.preview(directory, PRESETS))
    assert get(main) == "recreated"


def test_first_conflict_and_delete_edit_conflict(homes):
    directory, main, sub = homes
    main.write_text('model="first"\n' + slot("one"))
    sub.write_text(slot("two"))
    groups = ("presets", "model")
    plan = sync.preview(directory, groups)
    assert plan.conflicts == {SLOT: (".codex", "alpha")}
    sync.apply(plan)
    assert (get(main), get(sub)) == ("one", "two")
    assert tomllib.loads(sub.read_text())["model"] == "first"
    sync.apply(sync.preview(directory, PRESETS, {SLOT: "alpha"}))
    assert get(main) == "two"
    sub.write_text("# removed\n")
    main.write_text(slot("three"))
    plan = sync.preview(directory, PRESETS)
    assert plan.deletions == {SLOT: ("alpha",)}
    assert not plan.changes
    sync.apply(sync.preview(directory, PRESETS, {SLOT: "alpha"}))
    assert not get(main)
    with pytest.raises(ValueError):
        sync.preview(directory, PRESETS, {SLOT: "alpha"})


def test_reject_stale_snapshot_and_corrupt_baseline(homes):
    directory, main, sub = homes
    sub.write_text(slot("before"))
    plan = sync.preview(directory, PRESETS)
    sub.write_text(slot("after"))
    with pytest.raises(ValueError):
        sync.apply(plan)
    assert not main.exists()
    sync.apply(sync.preview(directory, PRESETS))
    main.unlink()
    sync.apply(sync.preview(directory, PRESETS))
    assert get(main) == get(sub) == "after"
    (directory / "config-sync-baseline.json").write_text("{}")
    with pytest.raises(ValueError):
        sync.preview(directory, PRESETS)


def test_auto_off_then_save_create_switch_and_skip_busy(homes):
    directory, main, sub = homes
    main.write_text('model="first"\n')
    sub.write_text('model="second"\n' + slot("test"))
    assert sync.preferences(directory)[0] is False
    sync.automatic(directory)
    assert not get(main)
    sync.save_preferences(directory, True, PRESETS)
    with sync._lock(directory):
        sync.automatic(directory)
        assert not get(main)
    new = create_home("beta", directory=directory)
    assert new == home_path("beta")
    assert get(new / "config.toml") == get(main) == "test"
    assert tomllib.loads(sub.read_text())["model"] == "second"
    sub.write_text(slot("updated"))
    set_default(directory, DefaultPlan(home_ref("beta"), ".codex"))
    assert get(main) == "updated"
    for path in (main, sub):
        assert (path.parent / "auth.json").read_text() == "private-" + path.parent.name
    sync.save_preferences(directory, False, PRESETS)
    prefs = json.loads((directory / "config-sync.json").read_text())
    assert prefs["enabled"] is False and prefs["groups"] == ["presets"]


def test_categories_remain_independent(homes):
    directory, main, sub = homes
    main.write_text('[tui]\ntheme="dark"\n')
    sub.write_text(slot("kept"))
    sync.apply(sync.preview(directory, ("ui",)))
    assert get(main) is None and get(sub) == "kept"
    sync.apply(sync.preview(directory, PRESETS))
    assert get(main) == "kept"
    assert not sync.preview(directory, ("ui",)).changes
    with pytest.raises(ValueError):
        sync.preview(directory, ("mcp_servers",))


def test_unrelated_changes_and_conflicting_deletion_are_independent(homes):
    directory, main, sub = homes
    sub.write_text(slot("initial"))
    sync.apply(sync.preview(directory, PRESETS))
    main.write_text('[tui]\ntheme = "dark"\n')
    sub.write_text(slot("edited"))
    groups = ("ui", "presets")
    sync.save_preferences(directory, True, groups)
    sync.automatic(directory)
    assert tomllib.loads(sub.read_text())["tui"]["theme"] == "dark"
    assert get(main) is None and get(sub) == "edited"
    plan = sync.preview(directory, groups)
    assert plan.deletions[SLOT] == (".codex",)
    sync.apply(sync.preview(directory, groups, {SLOT: "alpha"}))
    assert get(main) == "edited"


def test_invalid_home_never_partially_publishes_or_logs_input(homes, monkeypatch):
    from codex_auto import storage

    directory, main, sub = homes
    logs = []
    monkeypatch.setattr(storage, "log_note", lambda _, line: logs.append(line))
    sync.save_preferences(directory, True, PRESETS)
    main.write_text(slot("private-test-text"))
    sub.write_text("invalid...")
    sync.automatic(directory)
    assert logs and "private-test-text" not in repr(logs)
    assert sub.read_text() == "invalid..."
    assert not (directory / "config-sync-baseline.json").exists()
