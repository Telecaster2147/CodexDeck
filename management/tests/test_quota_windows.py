import pytest

from codex_auto import home_wake, show
from codex_auto.quota_view import read_quota
from codex_auto.rotation import RotationState
from codexdeck_management.panel_data import quota_summary

NOW = 1_700_000_000
RESET = NOW + 3600


def window(minutes, used=20):
    return {"windowDurationMins": minutes, "usedPercent": used, "resetsAt": RESET}


@pytest.mark.parametrize(
    "primary,secondary,short,week,other",
    [
        (window(10080), None, False, True, None),
        (None, window(10080), False, True, None),
        (window(10080), window(300), True, True, None),
        (window(120), None, False, False, "2h"),
        (window(None), None, None, None, "?"),
    ],
)
def test_window_duration_drives_cache_and_display(tmp_path, monkeypatch, primary, secondary,
                                                  short, week, other):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".codex").mkdir()
    state = RotationState(tmp_path)
    state.mark_blocked(".codex", NOW)
    snapshot = home_wake.parse_snapshot({"rateLimits": {"primary": primary, "secondary": secondary}})
    version = state.quota_version(".codex")
    assert home_wake.publish_status(state, ".codex", version, snapshot, NOW, False)[1:] == ("可用", None)
    home_wake.save_snapshot(
        tmp_path, {}, ".codex", {}, "fixture", snapshot, NOW, quota_revision=version[0] + 1,
    )
    view = read_quota(state=state, now=NOW, group="")
    row, = view.rows
    assert (row.short_applicable, row.week_applicable) == (short, week)
    assert (view.short.not_applicable, view.week.not_applicable) == (short is False, week is False)
    assert view.available_count == 1
    text = show.format_quota_row(row, NOW, color=False)
    if short is False:
        assert "5h 不适用" in text
        assert "5h N/A" in quota_summary(view, lang="en")
    if other is not None:
        other_window, = row.other_windows
        assert other_window.label == other and other_window.remaining == 80
        assert other_window.reset == RESET
        assert f"{other} 剩 80%" in text
    stale, = read_quota(state=state, now=RESET, group="").rows
    assert stale.stale and stale.short is None and stale.week is None
    assert (stale.short_applicable, stale.week_applicable) == (short, week)


def test_legacy_unknown_window_never_inherits_stale_exhaustion(tmp_path, monkeypatch):
    from codex_auto.quota_view import quota_row

    monkeypatch.setenv("HOME", str(tmp_path))
    state = RotationState(tmp_path)
    entry = {"status": {"short": None, "week": None, "incomplete": False,
                        "other": [{"used": 100, "reset": RESET}]}}
    row = quota_row(state, ".codex", NOW, entry, exists=True, in_scope=True)
    assert not row.available and row.limit_reason == "其他额度限制或服务拒绝"
    assert row.short_applicable is None and row.week_applicable is None
    state.clear_block(".codex")
    row = quota_row(state, ".codex", NOW, entry, exists=True, in_scope=True)
    assert row.stale and row.available and row.other_windows[0].remaining is None
