from __future__ import annotations

import hashlib
import json
import shutil
import tomllib

import pytest

from codex_auto import config_edit as edit
from codex_auto import config_sync as sync
from codex_auto.config_field_values import FIELDS
from codex_auto.config_fields import GROUPS


@pytest.fixture
def multi_homes(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CODEX_AUTO_DIR", raising=False)
    main = tmp_path / ".codex"
    work = tmp_path / ".multicodex" / "work"
    backup = tmp_path / ".multicodex" / "backup"
    for path in (main, work, backup):
        path.mkdir(parents=True)
    return (
        tmp_path / "state",
        main / "config.toml",
        work / "config.toml",
        backup / "config.toml",
    )


def test_field_specs_cover_all_groups_and_22_editable_fields():
    all_keys = {key for group in GROUPS for key in FIELDS[group]}
    assert set(edit.FIELD_SPECS) == all_keys
    assert len(edit.EDITABLE_FIELDS) == 22

    editable_by_group = {
        group: [key for key in FIELDS[group] if edit.field_spec(key).editable]
        for group in GROUPS
    }
    assert len(editable_by_group["ui"]) == 10
    assert len(editable_by_group["model"]) == 7
    assert len(editable_by_group["agents"]) == 5
    assert editable_by_group["presets"] == []
    assert editable_by_group["keymap"] == []

    assert edit.field_spec("tui.resume_cwd").choices == ("current", "session")
    assert edit.field_spec("model_reasoning_effort").choices == (
        "none", "minimal", "low", "medium", "high", "xhigh", "max", "persistent",
    )
    assert edit.field_spec("agents.default_subagent_reasoning_effort").choices == (
        "none", "minimal", "low", "medium", "high", "xhigh", "max", "persistent",
    )
    sidebar = edit.field_spec("tui.sidebar_width_percent")
    assert sidebar.kind == "int" and sidebar.minimum == 1 and sidebar.maximum == 100
    depth = edit.field_spec("agents.max_depth")
    assert depth.kind == "int" and depth.minimum == 0 and depth.maximum == 2**31 - 1

    for key in edit.EDITABLE_FIELDS:
        spec = edit.field_spec(key)
        assert spec.description("zh") and spec.description("en")
        assert spec.hint("zh") and spec.hint("en")
        assert not spec.sensitive

    for digit in range(10):
        spec = edit.field_spec(f"tui.presets.{digit}")
        assert spec.sensitive and not spec.editable and spec.kind == "preset"

    keymap_spec = edit.field_spec("tui.keymap.chat.open_presets")
    assert not keymap_spec.sensitive and not keymap_spec.editable and keymap_spec.kind == "keymap"

    with pytest.raises(ValueError) as exc:
        edit.field_spec("secret_custom_field")
    assert "secret_custom_field" not in str(exc.value)


def test_format_value_presets_masking_reveal_and_credential_rejection():
    prompt = "秘密提示内容\nline two"
    preset = {"label": "Daily Review", "input": prompt}
    expected_bytes = len(prompt.encode("utf-8"))
    expected_hash = hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:8]

    masked_zh = edit.format_value("tui.presets.0", preset, lang="zh")
    masked_en = edit.format_value("tui.presets.0", preset, lang="en")
    assert "Daily Review" in masked_zh and f"{expected_bytes} B" in masked_zh
    assert f"#{expected_hash}" in masked_zh and "正文已隐藏" in masked_zh
    assert "秘密提示内容" not in masked_zh and "line two" not in masked_zh
    assert "hidden" in masked_en and "秘密提示内容" not in masked_en

    unlabeled = edit.format_value("tui.presets.1", {"input": prompt}, lang="en")
    assert unlabeled == f"[hidden · {expected_bytes} B · #{expected_hash}]"

    revealed = edit.format_value("tui.presets.0", preset, reveal_presets=True)
    assert revealed == f"Daily Review: {prompt}"

    assert edit.format_value("model", edit.UNSET, lang="zh") == "(未设置)"
    assert edit.format_value("model", None, lang="en") == "(unset)"
    assert edit.format_value("tui.vim_mode_default", True) == "true"
    assert edit.format_value("tui.vim_mode_default", False) == "false"
    assert edit.format_value("tui.sidebar_width_percent", 35) == "35"
    assert edit.format_value("tui.status_line", ["model", "branch"]) == "model, branch"
    assert edit.format_value("tui.status_line", [], lang="zh") == "(空列表)"
    assert edit.format_value("tui.status_line", [], lang="en") == "(empty)"
    assert edit.format_value("tui.keymap.chat.toggle_voice", [], lang="en") == "(disabled)"
    assert edit.format_value("tui.keymap.chat.open_presets", ["alt-p", "F9"]) == "alt-p, F9"

    secret_token = "sk-" + "ab12cd34" * 3
    for key, bad_val in (
        ("tui.presets.0", {"input": f"use {secret_token}"}),
        ("tui.presets.0", {"input": "Authorization: Bearer super_secret_token_value_1234"}),
        ("model", secret_token),
    ):
        with pytest.raises(ValueError) as exc:
            edit.format_value(key, bad_val, reveal_presets=True)
        assert secret_token not in str(exc.value)
        assert "super_secret_token_value_1234" not in str(exc.value)

    assert edit.format_editable_input("tui.status_line", ["model", "cwd"]) == "model, cwd"
    assert edit.format_editable_input("tui.status_line", []) == ""
    assert edit.format_editable_input("model", edit.UNSET) == ""
    assert edit.format_editable_input("features.fast_mode", True) == "true"


def test_parse_input_covers_all_five_kinds_and_sanitizes_errors():
    # bool
    assert edit.parse_input("tui.vim_mode_default", "true") is True
    assert edit.parse_input("tui.vim_mode_default", "开启") is True
    assert edit.parse_input("tui.vim_mode_default", "0") is False
    assert edit.parse_input("tui.vim_mode_default", "off") is False
    with pytest.raises(ValueError) as exc:
        edit.parse_input("tui.vim_mode_default", "INVALID_BOOL_TOKEN")
    assert "INVALID_BOOL_TOKEN" not in str(exc.value)

    # enum
    assert edit.parse_input("model_reasoning_effort", "HIGH") == "high"
    assert edit.parse_input("tui.resume_cwd", "session") == "session"
    with pytest.raises(ValueError) as exc:
        edit.parse_input("model_reasoning_effort", "ultra_secret_mode")
    assert "ultra_secret_mode" not in str(exc.value)

    # int
    assert edit.parse_input("tui.sidebar_width_percent", "40") == 40
    assert edit.parse_input("agents.max_depth", "0") == 0
    assert edit.parse_input("model_context_window", "200000") == 200000
    for key, bad in (
        ("tui.sidebar_width_percent", "0"),
        ("tui.sidebar_width_percent", "101"),
        ("agents.max_depth", "-1"),
        ("agents.max_threads", "0"),
        ("agents.max_threads", "12.5"),
        ("agents.max_threads", "not_a_number_999"),
    ):
        with pytest.raises(ValueError) as exc:
            edit.parse_input(key, bad)
        assert "not_a_number_999" not in str(exc.value)

    # identifier
    assert edit.parse_input("model", "gpt-5.4") == "gpt-5.4"
    secret = "sk-" + "sensitive99" * 2
    example_id = "AKIA" + "IOSFODNN7EXAMPLE"
    for bad in ("", "/private/path/theme", secret, example_id):
        with pytest.raises(ValueError) as exc:
            edit.parse_input("tui.theme", bad)
        assert secret not in str(exc.value)
        assert "/private/path/theme" not in str(exc.value)
        assert example_id not in str(exc.value)

    # identifiers
    assert edit.parse_input("tui.status_line", "") == []
    assert edit.parse_input("tui.status_line", "model, branch，cwd") == ["model", "branch", "cwd"]
    for bad in ("model,,branch", f"model, {secret}"):
        with pytest.raises(ValueError) as exc:
            edit.parse_input("tui.status_line", bad)
        assert secret not in str(exc.value)

    # non-editable fields
    with pytest.raises(ValueError):
        edit.parse_input("tui.presets.0", "cannot edit directly")
    with pytest.raises(ValueError):
        edit.parse_input("tui.keymap.chat.open_presets", "alt-p")


def test_inspect_homes_statuses_deltas_conflict_previews_and_privacy(multi_homes):
    directory, main, work, backup = multi_homes
    main.write_text(
        'model = "gpt-5"\n'
        'model_reasoning_effort = "high"\n'
        '[tui]\n'
        'vim_mode_default = true\n'
        'theme = "dark"\n'
        '[tui.presets.0]\n'
        'label = "Audit"\n'
        'input = "TOP_SECRET_MAIN_PROMPT"\n'
        '[tui.keymap.chat]\n'
        'open_presets = "alt-p"\n'
    )
    work.write_text(
        'model = "gpt-5"\n'
        'model_reasoning_effort = "low"\n'
        '[tui]\n'
        'vim_mode_default = true\n'
        '[tui.presets.0]\n'
        'label = "Audit"\n'
        'input = "TOP_SECRET_WORK_PROMPT"\n'
    )
    # backup has no config.toml yet

    snap = edit.inspect_homes(directory)
    assert snap.homes == (".codex", "backup", "work")
    assert not directory.exists()

    # Privacy: repr must NEVER leak live values or presets
    snap_repr = repr(snap)
    assert "TOP_SECRET_MAIN_PROMPT" not in snap_repr
    assert "TOP_SECRET_WORK_PROMPT" not in snap_repr
    assert "gpt-5" not in snap_repr
    assert "alt-p" not in snap_repr

    # Status classification across the 3 Homes
    assert snap.field_row("model").status == "partial"  # set in 2/3 with same value
    assert snap.field_row("model_reasoning_effort").status == "conflict"  # high vs low
    assert snap.field_row("tui.theme").status == "partial"  # set in 1/3
    assert snap.field_row("review_model").status == "unset"  # set in 0/3
    assert snap.field_row("tui.presets.0").status == "conflict"
    assert snap.field_row("tui.presets.1") is None  # empty preset slots omitted by default
    assert snap.field_row("tui.keymap.chat.open_presets").status == "partial"

    # include_empty_presets=True includes all 10 slots
    snap_all_presets = edit.inspect_homes(directory, ("presets",), include_empty_presets=True)
    assert len(snap_all_presets.fields) == 10

    # Set same value across all 3 Homes to verify "same"
    backup.write_text('model = "gpt-5"\n')
    snap2 = edit.inspect_homes(directory)
    assert snap2.field_row("model").status == "same"
    assert edit.field_summary(snap2.field_row("model"), lang="en") == "gpt-5"
    assert edit.field_summary(snap2.field_row("tui.theme"), lang="en") == "dark (1/3)"
    assert edit.field_summary(snap2.field_row("model_reasoning_effort"), lang="zh") == "2 个不同值"
    assert edit.field_summary(snap2.field_row("review_model"), lang="zh") == "(未设置)"

    # Conflict previews show actual values, Delete for unset, and masked presets by default
    assert edit.conflict_value_preview(snap2, "model_reasoning_effort", ".codex") == "high"
    assert edit.conflict_value_preview(snap2, "model_reasoning_effort", "work") == "low"
    assert edit.conflict_value_preview(snap2, "model_reasoning_effort", "backup", lang="zh") == "删除"
    assert edit.conflict_value_preview(snap2, "model_reasoning_effort", "backup", lang="en") == "Delete"

    masked_preview = edit.conflict_value_preview(snap2, "tui.presets.0", ".codex", lang="zh")
    assert "Audit" in masked_preview and "正文已隐藏" in masked_preview
    assert "TOP_SECRET_MAIN_PROMPT" not in masked_preview
    revealed_preview = edit.conflict_value_preview(
        snap2, "tui.presets.0", ".codex", reveal_presets=True, lang="zh"
    )
    assert "TOP_SECRET_MAIN_PROMPT" in revealed_preview

    # plan_value_deltas shows old -> new and masks presets unless explicitly revealed
    sync_plan = sync.preview(directory, GROUPS, {"tui.presets.0": ".codex"})
    deltas = edit.plan_value_deltas(snap2, sync_plan, lang="en")
    assert "TOP_SECRET_MAIN_PROMPT" not in repr(deltas)
    assert "TOP_SECRET_WORK_PROMPT" not in repr(deltas)

    preset_work_delta = next(d for d in deltas if d.home == "work" and d.field == "tui.presets.0")
    assert "TOP_SECRET_MAIN_PROMPT" not in preset_work_delta.after_text
    assert "TOP_SECRET_WORK_PROMPT" not in preset_work_delta.before_text
    assert "hidden" in preset_work_delta.after_text and preset_work_delta.source == ".codex"

    revealed_deltas = edit.plan_value_deltas(snap2, sync_plan, reveal_presets=True, lang="en")
    revealed_preset = next(
        d for d in revealed_deltas if d.home == "work" and d.field == "tui.presets.0"
    )
    assert "TOP_SECRET_WORK_PROMPT" in revealed_preset.before_text
    assert "TOP_SECRET_MAIN_PROMPT" in revealed_preset.after_text

    theme_delta = next(d for d in deltas if d.home == "work" and d.field == "tui.theme")
    assert theme_delta.before_text == "(unset)" and theme_delta.after_text == "dark"


def test_preview_and_apply_edit_all_homes_converges_baseline(multi_homes):
    directory, main, work, backup = multi_homes
    main.write_text('# keep comment\napproval_policy = "on-request"\nmodel_reasoning_effort = "low"\n')
    work.write_text('model_reasoning_effort = "high"\n')
    # backup has no config.toml yet

    plan = edit.preview_edit(directory, "model_reasoning_effort", "medium")
    assert plan.field == "model_reasoning_effort"
    assert plan.group == "model"
    assert plan.targets == (".codex", "backup", "work")
    assert plan.changes == {
        ".codex": ("low", "medium"),
        "backup": (edit.UNSET, "medium"),
        "work": ("high", "medium"),
    }
    assert plan.baseline_changed and not plan.no_op
    assert "medium" not in repr(plan) and "low" not in repr(plan)
    assert not directory.exists() and not backup.exists()

    deltas = edit.edit_plan_deltas(plan, lang="en")
    assert deltas == (
        (".codex", "low", "medium"),
        ("backup", "(unset)", "medium"),
        ("work", "high", "medium"),
    )

    edit.apply_edit(plan)

    # All 3 Homes updated, comments and non-whitelisted settings preserved
    assert "# keep comment" in main.read_text()
    assert tomllib.loads(main.read_text())["approval_policy"] == "on-request"
    for path in (main, work, backup):
        assert tomllib.loads(path.read_text())["model_reasoning_effort"] == "medium"
    assert (backup.stat().st_mode & 0o777) == 0o600

    # Baseline contains ONLY hashes/identities, ZERO source values
    baseline_text = (directory / "config-sync-baseline.json").read_text()
    assert "medium" not in baseline_text and "low" not in baseline_text
    baseline_obj = json.loads(baseline_text)
    assert "model_reasoning_effort" in baseline_obj["fields"]

    # Subsequent config_sync.preview() sees clean convergence: 0 conflicts, 0 changes, no baseline diff
    after_sync = sync.preview(directory, ("model",))
    assert not after_sync.changes
    assert not after_sync.conflicts
    assert not after_sync.baseline_changed

    # Repeating the exact same edit is a clean no-op
    noop = edit.preview_edit(directory, "model_reasoning_effort", "medium")
    assert noop.no_op and not noop.changes and not noop.baseline_changed


def test_single_home_edit_then_converging_edit_and_unset_removed_baseline(multi_homes):
    directory, main, work, backup = multi_homes
    # Start converged on all 3 Homes
    edit.apply_edit(edit.preview_edit(directory, "tui.vim_mode_default", True))
    assert not sync.preview(directory, ("ui",)).changes

    # Edit ONLY work -> False (diverges from .codex & backup, baseline stays at True)
    single = edit.preview_edit(directory, "tui.vim_mode_default", False, targets=("work",))
    assert single.targets == ("work",)
    assert single.changes == {"work": (True, False)}
    assert not single.baseline_changed and not single.no_op
    edit.apply_edit(single)

    assert tomllib.loads(work.read_text())["tui"]["vim_mode_default"] is False
    assert tomllib.loads(main.read_text())["tui"]["vim_mode_default"] is True

    # config_sync sees work as a clean 1-way edit from baseline, NOT a false conflict
    sync_plan = sync.preview(directory, ("ui",))
    assert not sync_plan.conflicts
    assert sync_plan.sources == {"tui.vim_mode_default": "work"}
    assert sync_plan.changes == {
        ".codex": {"tui.vim_mode_default": False},
        "backup": {"tui.vim_mode_default": False},
    }

    # Edit remaining Homes -> False so all converge again
    converge = edit.preview_edit(
        directory, "tui.vim_mode_default", False, targets=(".codex", "backup")
    )
    assert converge.baseline_changed
    edit.apply_edit(converge)
    assert not sync.preview(directory, ("ui",)).changes
    assert not sync.preview(directory, ("ui",)).conflicts
    assert not sync.preview(directory, ("ui",)).baseline_changed

    # Clear/unset across all Homes -> records `removed` baseline so old copies don't resurrect it
    clear_plan = edit.preview_edit(directory, "tui.vim_mode_default", None)
    assert clear_plan.baseline_changed and not clear_plan.no_op
    assert clear_plan.changes == {
        ".codex": (False, edit.UNSET),
        "backup": (False, edit.UNSET),
        "work": (False, edit.UNSET),
    }
    edit.apply_edit(clear_plan)
    for path in (main, work, backup):
        assert "vim_mode_default" not in tomllib.loads(path.read_text()).get("tui", {})

    after_clear = sync.preview(directory, ("ui",))
    assert not after_clear.changes and not after_clear.conflicts and not after_clear.baseline_changed

    # Newly imported Home carrying the old False value is cleaned instead of resurrecting it
    clone = work.parent.parent / "imported"
    clone.mkdir()
    (clone / "config.toml").write_text("[tui]\nvim_mode_default = false\n")
    resurrect_check = sync.preview(directory, ("ui",))
    assert not resurrect_check.conflicts
    assert resurrect_check.changes == {"imported": {"tui.vim_mode_default": None}}


def test_clear_unbaselined_field_and_presets_keymap_clear_only(multi_homes):
    directory, main, work, _ = multi_homes
    main.write_text(
        '[tui.presets.0]\nlabel = "Secret"\ninput = "PRIVATE_PRESET_BODY"\n'
        '[tui.keymap.chat]\nopen_presets = "alt-p"\n'
    )

    # Non-None direct edit on presets / keymap is rejected
    with pytest.raises(ValueError) as exc:
        edit.preview_edit(directory, "tui.presets.0", {"input": "NEW_SECRET_PROMPT"})
    assert "NEW_SECRET_PROMPT" not in str(exc.value)
    with pytest.raises(ValueError):
        edit.preview_edit(directory, "tui.keymap.chat.open_presets", "ctrl-p")

    # Clearing presets & keymap IS allowed and never leaks preset content in repr or baseline
    clear_preset = edit.preview_edit(directory, "tui.presets.0", None)
    assert "PRIVATE_PRESET_BODY" not in repr(clear_preset)
    assert not clear_preset.baseline_changed  # wasn't previously baselined
    edit.apply_edit(clear_preset)
    assert not work.exists()  # untouched Home without config.toml stays absent
    assert "presets" not in tomllib.loads(main.read_text()).get("tui", {})
    assert not sync.preview(directory, ("presets",)).changes

    clear_keymap = edit.preview_edit(directory, "tui.keymap.chat.open_presets", None)
    edit.apply_edit(clear_keymap)
    assert "open_presets" not in tomllib.loads(main.read_text()).get("tui", {}).get("keymap", {}).get("chat", {})
    assert not sync.preview(directory, ("keymap",)).changes


def test_toctou_fingerprint_rejects_file_baseline_and_home_drift(multi_homes):
    directory, main, work, backup = multi_homes
    main.write_text('model = "alpha"\n')
    work.write_text('model = "alpha"\n')

    # Drift 1: target file modified between preview and apply
    plan1 = edit.preview_edit(directory, "model", "beta", targets=(".codex",))
    main.write_text('model = "gamma"\n')
    with pytest.raises(ValueError, match="请重新预览"):
        edit.apply_edit(plan1)
    assert tomllib.loads(main.read_text())["model"] == "gamma"

    # Drift 2: non-target Home modified between preview and apply
    plan2 = edit.preview_edit(directory, "model", "beta", targets=(".codex",))
    work.write_text('model = "delta"\n')
    with pytest.raises(ValueError, match="请重新预览"):
        edit.apply_edit(plan2)
    assert tomllib.loads(main.read_text())["model"] == "gamma"

    # Drift 3: baseline changed between preview and apply
    plan3 = edit.preview_edit(directory, "model", "beta")
    sync.apply(sync.preview(directory, ("ui",)))
    directory_baseline = directory / "config-sync-baseline.json"
    directory_baseline.write_text(
        json.dumps({"version": 1, "fields": {"tui.theme": {"hash": "0" * 64, "homes": {}}}}),
    )
    with pytest.raises(ValueError, match="请重新预览"):
        edit.apply_edit(plan3)

    # Drift 4: target Home removed between preview and apply
    directory_baseline.unlink()
    plan4 = edit.preview_edit(directory, "model", "beta", targets=("backup",))
    shutil.rmtree(backup.parent)
    with pytest.raises(ValueError, match="请重新预览"):
        edit.apply_edit(plan4)

    # Drift 5: new Home added between preview and apply
    plan5 = edit.preview_edit(directory, "model", "beta")
    (work.parent.parent / "extra").mkdir()
    with pytest.raises(ValueError, match="请重新预览"):
        edit.apply_edit(plan5)


def test_rejects_invalid_targets_symlink_home_and_busy_lock(multi_homes, tmp_path):
    directory, main, work, _ = multi_homes
    main.write_text('model = "alpha"\n')

    for bad_targets in ("work", (), ("missing_home",)):
        with pytest.raises(ValueError):
            edit.preview_edit(directory, "model", "beta", targets=bad_targets)

    # Busy lock prevents apply_edit
    plan = edit.preview_edit(directory, "model", "beta")
    with sync._lock(directory):
        with pytest.raises(OSError):
            edit.apply_edit(plan)
    assert tomllib.loads(main.read_text())["model"] == "alpha"

    # Symlink default Home is rejected by both inspect_homes and preview_edit
    real_main = tmp_path / "real_codex"
    shutil.move(str(main.parent), str(real_main))
    main.parent.symlink_to(real_main)
    with pytest.raises(ValueError, match="链接"):
        edit.inspect_homes(directory)
    with pytest.raises(ValueError, match="链接"):
        edit.preview_edit(directory, "model", "beta")


def test_copy_preset_from_source_home_syncs_and_converges(multi_homes):
    directory, main, work, backup = multi_homes
    main.write_text('[tui.presets.0]\nlabel = "Daily"\ninput = "check status"\n')
    work.write_text("")
    backup.write_text("")

    plan = edit.preview_copy_from_home(directory, "tui.presets.0", ".codex")
    assert not plan.no_op and set(plan.changes) == {"work", "backup"}
    assert "check status" not in repr(plan)
    edit.apply_edit(plan)

    for cfg in (main, work, backup):
        parsed = tomllib.loads(cfg.read_text())
        assert parsed["tui"]["presets"]["0"] == {"label": "Daily", "input": "check status"}
    assert "check status" not in (directory / "config-sync-baseline.json").read_text()
    follow_up = sync.preview(directory, ("presets",))
    assert not follow_up.conflicts and not any(follow_up.changes.values())


def _cached_model(config, model, *, persistent=True):
    (config.parent / "models_cache.json").write_text(json.dumps({
        "models": [{"slug": model, "supported_reasoning_levels": [
            {"effort": "persistent" if persistent else "high"}
        ]}]
    }))


def test_persistent_edit_checks_target_model_and_catalog_again(multi_homes):
    state, main, work, backup = multi_homes
    for config in (main, work, backup):
        config.write_text('model = "model-a"\n')
    _cached_model(main, "model-a")
    with pytest.raises(ValueError, match="Persistent"):
        edit.preview_edit(state, "model_reasoning_effort", "persistent")
    plan = edit.preview_edit(state, "model_reasoning_effort", "persistent", [".codex"])
    _cached_model(main, "model-a", persistent=False)
    with pytest.raises(ValueError, match="Persistent"):
        edit.apply_edit(plan)
    _cached_model(main, "model-a")
    edit.apply_edit(edit.preview_edit(state, "model_reasoning_effort", "persistent", [".codex"]))
    assert tomllib.loads(main.read_text())["model_reasoning_effort"] == "persistent"
    with pytest.raises(ValueError, match="Persistent"):
        edit.preview_edit(state, "model", "model-b", [".codex"])


def test_persistent_sync_checks_destination_models(multi_homes):
    state, main, work, backup = multi_homes
    main.write_text('model = "model-a"\nmodel_reasoning_effort = "persistent"\n')
    for config in (work, backup):
        config.write_text('model = "model-a"\n')
    _cached_model(work, "model-a")
    with pytest.raises(ValueError, match="Persistent"):
        sync.preview(state, ("model",))
    _cached_model(backup, "model-a")
    plan = sync.preview(state, ("model",))
    _cached_model(backup, "model-a", persistent=False)
    with pytest.raises(ValueError, match="Persistent"):
        sync.apply(plan)
    assert "model_reasoning_effort" not in work.read_text()


def test_persistent_child_effort_follows_effective_model(multi_homes):
    state, main, _, _ = multi_homes
    main.write_text('model = "model-a"\n')
    _cached_model(main, "model-a")
    field = "agents.default_subagent_reasoning_effort"
    edit.apply_edit(edit.preview_edit(state, field, "persistent", [".codex"]))
    with pytest.raises(ValueError, match="Persistent"):
        edit.preview_edit(state, "agents.default_subagent_model", "model-b", [".codex"])
    with pytest.raises(ValueError, match="Persistent"):
        edit.preview_edit(state, "model", "model-b", [".codex"])


def test_persistent_preview_invalidated_by_changed_catalog(multi_homes):
    state, main, _, _ = multi_homes
    main.write_text('model = "model-a"\n')
    _cached_model(main, "model-a")
    plan = edit.preview_edit(state, "model_reasoning_effort", "persistent", [".codex"])
    cache = main.parent / "models_cache.json"
    cache.write_text(cache.read_text() + "\n")
    with pytest.raises(ValueError, match="重新预览"):
        edit.apply_edit(plan)
    assert "model_reasoning_effort" not in main.read_text()
