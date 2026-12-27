from rich.text import Text

from codexdeck_management.panel_common import sanitize_rich_text


def test_dialog_preserves_safe_spans_and_limits_whole_lines():
    source = Text("Heading\n")
    source.stylize("bold", 0, 7)
    source.append("中文很长的内容", style="yellow")
    source.append("\nx\u202ey", style="green")
    result = sanitize_rich_text(source, max_cells=12)
    assert result.plain == "Heading\n中文很长...\nx<U+202E>y"
    assert len(result.spans) == 1 and result.spans[0].style == "bold"
    assert "\u202e" in source.plain and len(source.spans) == 3


def test_dialog_redacts_across_lines_and_style_boundaries():
    source = Text("token=", style="dim")
    source.append("fixture-value", style="red")
    source.append("\n-----BEGIN PRIVATE KEY-----\nfixture-body\n-----END PRIVATE KEY-----")
    for value in (source.plain, source):
        result = sanitize_rich_text(value)
        assert "fixture" not in result.plain
        assert "REDACTED" in result.plain and not result.spans
