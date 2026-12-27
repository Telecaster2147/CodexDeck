import pytest

from codex_auto.home_wake import Snapshot, load_snapshots, parse_snapshot, save_snapshot
from codex_auto.plans import plan_label
from codex_auto.quota_view import quota_row
from codex_auto.rotation import RotationState
from codex_auto.show import format_quota_row


@pytest.mark.parametrize(
    "value, expected, label",
    [
        (None, None, "—"),
        ("", None, "—"),
        ({"token": "private"}, None, "—"),
        ("future-private-label\n", "unknown", "未知"),
        ("unknown", "unknown", "未知"),
        ("plus", "plus", "Plus"),
        ("prolite", "prolite", "Pro Lite"),
        ("promax", "promax", "Pro Max"),
        ("business", "business", "Business"),
        (" GO ", "go", "Go"),
        ("pro", "pro", "Pro"),
        ("team", "team", "Team"),
        ("self_serve_business_prolite", "self_serve_business_prolite", "Self-serve Business Pro Lite"),
        ("self_serve_business_usage_based", "self_serve_business_usage_based", "Self-serve Business Usage-based"),
        ("ent26", "ent26", "Ent26"),
        ("hc_consumption", "hc_consumption", "HC Consumption"),
        ("law", "law", "Law"),
        ("finserv", "finserv", "Financial Services"),
        ("enterprise_cbp_automation", "enterprise_cbp_automation", "Enterprise CBP Automation"),
        ("enterprise_cbp_usage_based", "enterprise_cbp_usage_based", "Enterprise CBP Usage-based"),
        ("enterprise", "enterprise", "Enterprise"),
        ("edu", "edu", "Edu"),
        ("edu_plus", "edu_plus", "Edu Plus"),
        ("edu_pro", "edu_pro", "Edu Pro"),
        ("sci", "sci", "Sci"),
        ("sci_plus", "sci_plus", "Sci Plus"),
    ],
)
def test_plan_values_are_safe_and_use_selected_codex_bucket(value, expected, label):
    limits = {"primary": None, "secondary": None}
    legacy = {**limits, "planType": "free"}
    codex = {**limits, "planType": value}
    snapshot = parse_snapshot({
        "rateLimits": legacy,
        "rateLimitsByLimitId": {"other": {"planType": "team"}, "codex": codex},
    })
    assert snapshot.plan_type == expected
    assert plan_label(snapshot.plan_type) == label
    assert parse_snapshot({"rateLimits": legacy}).plan_type == "free"
    assert parse_snapshot({"rateLimits": limits}).plan_type is None
    assert plan_label("unknown", en=True) == "Unknown"


def test_plan_cache_replaces_values_without_affecting_quota(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".codex").mkdir()
    state = RotationState(tmp_path)
    limits = {
        "primary": {"windowDurationMins": 10080, "usedPercent": 20, "resetsAt": 200},
        "secondary": None,
    }
    saved = {}
    for identity, plan in (("first", "plus"), ("first", "promax"), ("second", "business"),
                           ("third", None), ("third", "future-private-label")):
        snapshot = parse_snapshot({"rateLimits": {**limits, "planType": plan}})
        assert snapshot.outcome(100, refresh_only=True) == "available"
        save_snapshot(tmp_path, saved, ".codex", saved.get(".codex", {}), identity, snapshot, 100)
        entry = load_snapshots(tmp_path)[".codex"]
        row = quota_row(state, ".codex", 100, entry, exists=True, in_scope=True)
        assert row.plan_type == snapshot.plan_type
        assert row.week == 80 and row.short_applicable is False
        expired = quota_row(state, ".codex", 201, entry, exists=True, in_scope=True)
        assert expired.plan_type == row.plan_type
        assert quota_row(state, ".codex", 100, entry, exists=False, in_scope=True).plan_type is None
    assert "future-private-label" not in (tmp_path / "home-wake.json").read_text()
    assert "套餐 未知" in format_quota_row(row, 100, confirmed=False, color=False)
    assert "旧值" in format_quota_row(row, 100, confirmed=False, color=False)


def test_legacy_and_untrusted_cached_plans(tmp_path):
    state = RotationState(tmp_path)
    assert Snapshot(None, None, False, False, False).plan_type is None
    entry = {"checked_at": 100, "status": {"short": {"used": 10, "reset": 200}}}
    row = quota_row(state, ".codex", 100, entry, exists=True, in_scope=True)
    assert row.short == 90 and row.plan_type is None
    entry["status"]["plan_type"] = "private-string"
    row = quota_row(state, ".codex", 201, entry, exists=True, in_scope=True)
    assert row.stale and row.plan_type == "unknown"
    assert "旧值" in format_quota_row(row, 201, color=False)
    assert "private-string" not in format_quota_row(row, 201, color=False)
