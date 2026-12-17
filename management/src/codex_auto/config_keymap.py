"""Supported Codex TUI keymap actions and binding syntax."""

from __future__ import annotations

import re

# Portable bindings use the action names from Codex's config schema.
KEYMAP = {
    "global": (
        "change_host choose_cloud_environment clear_terminal close_sidebar_tab copy "
        "equalize_pane_widths find_transcript focus_activity focus_main_composer focus_pane_left "
        "focus_pane_right focus_sidebar_content focus_sidebar_tabs hide_all_sidebars hide_pane "
        "leader maximize_pane_width minimize_pane_width move_divider_left move_divider_right "
        "open_agents open_external_editor open_transcript queue resize_panes select_transcript "
        "sidebar_down sidebar_up submit toggle_fast_mode toggle_pane_zoom toggle_raw_output "
        "toggle_shortcuts toggle_side_conversation toggle_vim_mode"
    ),
    "chat": (
        "decrease_reasoning_effort edit_queued_message increase_reasoning_effort interrupt_turn "
        "next_permission_mode open_presets previous_permission_mode prompt_stack_back scroll_down "
        "scroll_up skip_question toggle_voice toggle_voice_mute"
    ),
    "composer": (
        "history_search_next history_search_previous queue redo submit toggle_shortcuts undo"
    ),
    "editor": (
        "delete_backward delete_backward_word delete_forward delete_forward_word insert_newline "
        "kill_line_end kill_line_start kill_whole_line move_down move_left move_line_end "
        "move_line_start move_right move_up move_word_left move_word_right yank"
    ),
    "agents": (
        "archive delete fork hide new_task new_worktree next_group previous_group rename resume "
        "search stop toggle_grouping toggle_pin"
    ),
    "approval": (
        "approve approve_for_prefix approve_for_session cancel decline deny open_fullscreen open_thread"
    ),
    "list": (
        "accept cancel jump_bottom jump_top move_down move_left move_right move_up page_down page_up"
    ),
    "pager": (
        "close close_transcript find half_page_down half_page_up jump_bottom jump_top "
        "mark_markdown page_down page_up scroll_down scroll_up"
    ),
    "vim_normal": (
        "append_after_cursor append_line_end cancel_operator change_to_line_end delete_char "
        "delete_char_backward delete_to_line_end enter_insert enter_replace_mode find_backward "
        "find_forward insert_line_start jump_bottom jump_top move_down move_left move_line_end "
        "move_line_start move_right move_up move_word_backward move_word_end move_word_forward "
        "open_line_above open_line_below paste_after paste_before redo repeat_last_change "
        "replace_char start_change_operator start_delete_operator start_yank_operator "
        "substitute_char substitute_line till_backward till_forward undo yank_line"
    ),
    "vim_operator": (
        "cancel delete_line motion_down motion_find_backward motion_find_forward motion_jump_bottom "
        "motion_jump_top motion_left motion_line_end motion_line_start motion_right "
        "motion_till_backward motion_till_forward motion_up motion_word_backward motion_word_end "
        "motion_word_forward select_around_text_object select_inner_text_object yank_line"
    ),
    "vim_search": "backward forward next previous",
    "vim_text_object": (
        "backtick big_word braces brackets cancel double_quote parentheses single_quote word"
    ),
}
_NAMED_KEYS = {
    "enter", "return", "tab", "backspace", "esc", "escape", "delete", "del", "insert",
    "up", "down", "left", "right", "home", "end", "page-up", "page-down", "pageup",
    "pagedown", "pgup", "pgdn", "space", "spacebar", "minus",
} | {f"f{number}" for number in range(1, 25)}
_MODIFIER = re.compile(r"(ctrl|control|alt|option|shift|super|cmd|command)-")
_MODIFIER_ALIASES = {"control": "ctrl", "option": "alt", "cmd": "super", "command": "super"}


def _stroke(value: str) -> bool:
    used = set()
    while modifier := _MODIFIER.match(value):
        alias = modifier[1]
        canonical = _MODIFIER_ALIASES.get(alias, alias)
        if canonical in used:
            return False
        used.add(canonical)
        value = value[modifier.end():]
    return value in _NAMED_KEYS or (
        len(value) == 1 and value != "-" and value.isprintable()
    )


def _binding(value: object) -> bool:
    if type(value) is not str:
        return False
    strokes = value.lower().split()
    if len(strokes) == 2 and strokes[0] == "leader":
        return _stroke(strokes[1])
    return 1 <= len(strokes) <= 2 and all(_stroke(stroke) for stroke in strokes)


def bindings(value: object) -> bool:
    if type(value) is list:
        return all(_binding(item) for item in value)
    return _binding(value)
