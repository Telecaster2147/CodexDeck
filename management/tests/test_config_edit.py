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
        "none", "minimal", "low", "medium", "high", "xhigh", "max",
    )
    assert edit.field_spec("agents.default_subagent_reasoning_effort").choices == (
        "none", "minimal", "low", "medium", "high", "xhigh", "max",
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
    assert f"#{expected_hash}" in masked_zh and "已遮罩" in masked_zh
    assert "秘密提示内容" not in masked_zh and "line two" not in masked_zh
    assert "masked" in masked_en and "秘密提示内容" not in masked_en

    unlabeled = edit.format_value("tui.presets.1", {"input": prompt}, lang="en")
    assert unlabeled == f"[masked · {expected_bytes} B · #{expected_hash}]"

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
    for bad in ("", "/private/path/theme", secret, "AKIAIOSFODNN7EXAMPLE"):
        with pytest.raises(ValueError) as exc:
            edit.parse_input("tui.theme", bad)
        assert secret not in str(exc.value)
        assert "/private/path/theme" not in str(exc.value)
        assert "AKIAIOSFODNN7EXAMPLE" not in str(exc.value)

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
