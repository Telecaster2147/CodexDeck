from __future__ import annotations

import tomllib

import pytest
import tomlkit

from codex_auto.config_fields import DEFAULT_GROUPS, GROUPS, category, extract, render


def test_extract_is_limited_to_selected_fields_and_discards_source_comments():
    source = b'''# source comment
model = "gpt-example"
model_provider = "external"
approval_policy = "never"
[tui]
theme = "dark" # source theme comment
unknown = "private"
[tui.presets.0]
input = "Read docs/README.md and explain how authentication works."
[tui.presets.1]
input = """/goal
Keep going until the task is done."""
label = "Finish"
[tui.keymap.chat]
open_presets = ["ctrl-x p", "leader p", "F13"]
toggle_voice = []
unknown_action = "ignored"
[agents]
default_subagent_model = "gpt-example-mini"
[agents.worker]
config_file = "private.toml"
[mcp_servers.example]
command = "test"
[projects."/workspace-a"]
trust_level = "trusted"
'''
    fields = extract(source, DEFAULT_GROUPS)
    assert fields == {
        "tui.theme": "dark",
        "tui.presets.0": {"input": "Read docs/README.md and explain how authentication works."},
        "tui.presets.1": {"input": "/goal\nKeep going until the task is done.", "label": "Finish"},
        "tui.keymap.chat.open_presets": ["ctrl-x p", "leader p", "F13"],
        "tui.keymap.chat.toggle_voice": [],
    }
    assert extract(source, GROUPS) == {
        **fields,
        "model": "gpt-example",
        "agents.default_subagent_model": "gpt-example-mini",
    }
    assert b"source" not in render(b"", fields)
    assert [category(key) for key in fields] == ["ui", "presets", "presets", "keymap", "keymap"]


def test_render_changes_atomically_and_preserves_destination_content():
    destination = b'''# destination comment
approval_policy = "on-request"
[tui]
theme = "dark" # destination theme comment
[tui.presets.1] # destination slot comment
input = "Old" # destination prompt comment
label = "Remove"
[tui.presets.9]
input = "Other"
[tui.keymap.chat]
open_presets = "alt-p"
toggle_voice = "F9" # destination keymap comment
[model_providers.custom]
base_url = "https://example.com/api" # destination provider comment
'''
    changes = {
        "tui.theme": "light",
        "tui.presets.1": {"input": "/goal Finish"},
        "tui.keymap.chat.open_presets": None,
    }
    output = render(destination, changes)
    assert extract(output, DEFAULT_GROUPS) == {
        "tui.theme": "light",
        "tui.presets.1": {"input": "/goal Finish"},
        "tui.presets.9": {"input": "Other"},
        "tui.keymap.chat.toggle_voice": "F9",
    }
    assert render(output, changes) == output
    assert all(line in output for line in destination.splitlines() if line.startswith(b"#"))
    assert all(line.partition(b" # ")[2] in output for line in destination.splitlines() if b" # " in line)
    saved = tomllib.loads(output.decode())
    assert saved["approval_policy"] == "on-request"
    assert saved["model_providers"]["custom"]["base_url"] == "https://example.com/api"


@pytest.mark.parametrize("raw", [
    b'tui.presets.1.input = "old"\n',
    b'[tui]\npresets.1.input = "old"\n',
    b'[tui.presets.1]\ninput = "old"\n',
    b'tui = {presets = {1 = {input = "old"}}}\n',
])
def test_patch_existing_inline_dotted_and_sectioned_presets(raw):
    changes = {
        "tui.presets.1": None,
        "tui.presets.2": {"input": "/goal", "label": "New"},
        "tui.keymap.chat.open_presets": "ctrl-x p",
    }
    assert extract(render(raw, changes), DEFAULT_GROUPS) == {
        key: value for key, value in changes.items() if value is not None
    }


def test_removing_a_preset_keeps_following_standalone_comments():
    raw = b'[tui.presets.2]\ninput = "old"\n# preferences below\n[tui]\ntheme = "dark"\n'
    output = render(raw, {"tui.presets.2": None})
    assert b"# preferences below" in output
    assert extract(output, DEFAULT_GROUPS) == {"tui.theme": "dark"}


@pytest.mark.parametrize(("raw", "key"), [
    (b'[tui.theme]\n', "tui.theme"),
    (b'[[tui.theme]]\nother = "keep"\n', "tui.theme"),
    (b'[tui.presets.1]\ninput = "old"\nother = "keep"\n', "tui.presets.1"),
])
def test_render_refuses_to_replace_tables_containing_unsupported_config(raw, key):
    with pytest.raises(ValueError):
        render(raw, {key: None})


@pytest.mark.parametrize(("key", "value"), [
    ("api_key", None),
    ("approval_policy", "never"),
    ("model_provider", "custom"),
    ("tui.theme", "/workspace-a/private.tmTheme"),
    ("tui.theme", tomlkit.string("dark").comment("source private comment")),
    ("tui.sidebar_width_percent", True),
    ("tui.keymap.chat.unknown_action", "alt-x"),
    ("tui.keymap.chat.open_presets", ["alt-x", "not a binding"]),
    ("tui.presets.1", {"input": "look", "env": {"secret": "private"}}),
    ("tui.presets.1", {"input": "!test"}),
    ("tui.presets.1", {"input": "界" * 2667}),
    ("tui.presets.1", {"input": "inspect", "label": "OPENAI_API_KEY=placeholder-literal"}),
    ("tui.presets.1", {"input": "sk-" + "sample_" * 4}),
    ("tui.presets.10", {"input": "inspect"}),
    ("tui.presets.1.input", "partial update"),
    ("agents.worker.config_file", "private.toml"),
])
def test_render_rejects_unsupported_fields_and_values(key, value):
    with pytest.raises(ValueError):
        render(b"", {key: value})


def test_invalid_input_and_parser_errors_are_sanitized():
    source = b'[tui.presets.1]\ninput = "Authorization: Bearer TEST_PRIVATE_VALUE"\n'
    for raw in (source, b'[TEST_PRIVATE_VALUE\n', b"\xffTEST_PRIVATE_VALUE"):
        with pytest.raises(ValueError) as exc:
            extract(raw, DEFAULT_GROUPS)
        assert "TEST_PRIVATE_VALUE" not in str(exc.value)
        assert exc.value.__cause__ is None
