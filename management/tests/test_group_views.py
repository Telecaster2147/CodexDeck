from test_panel import auto_state as auto_state
from test_panel import snapshot

from codex_auto import quota_view
from codex_auto.rotation import RotationState


def test_overlapping_groups_share_one_local_read(auto_state, monkeypatch):
    state = RotationState(auto_state)
    state.set_group("side", ["other", "north"])
    snapshot(auto_state, {"west": 15, "north": 65, "other": 10})
    loads = []
    load = quota_view.load_snapshots

    def observe(path):
        loads.append(path)
        return load(path)

    monkeypatch.setattr(quota_view, "load_snapshots", observe)
    active, views = quota_view.read_quota_views(state, include_groups=True)
    assert loads == [auto_state]
    assert active == "work"
    assert views["work"].short.remaining == 120
    assert views["side"].short.remaining == 125
    assert views[None].short.remaining == 210
    assert [row.name for row in views["side"].rows if row.in_scope] == ["other", "north"]
    for group, view in views.items():
        assert view == quota_view.read_quota(state=state, group=group or "")


def test_group_views_share_identical_row_variants(auto_state):
    state = RotationState(auto_state)
    state.set_group("side", ["other"])
    state.set_group("sample", [".codex"])
    _, views = quota_view.read_quota_views(state, include_groups=True)
    rows = {group: {row.name: row for row in view.rows} for group, view in views.items()}
    assert rows["side"]["west"] is rows["sample"]["west"]
    assert rows["work"]["west"] is rows[None]["west"]
    assert not rows["side"]["west"].in_scope and rows["work"]["west"].in_scope
