from codexdeck_management.views.storage import breakdown, overview, prompt, size


def test_storage_estimates_separate_from_actual_usage():
    data = dict(bytes=100, homes=2, categories={"logs": 10, "sessions": 90},
                warnings=1, eligible_logs=2, log_estimate=36, dedup=None, history=0)
    assert "Skipped 1" in overview(data, True).plain
    assert "100 B" in overview(data, False).plain
    body = breakdown(data, True).plain
    assert "Eligible logs (2)  36 B" in body
    assert body.index("Sessions") < body.index("Logs")
    assert "deduplication  —" in body and "records  0 B" in body
    assert "冷历史记录" in breakdown(data, False).plain
    assert size(-42) == "−42 B"


def test_storage_review_is_scoped_to_one_database():
    row = dict(home="test", bytes=300, estimated_reclaim=42, token="hidden")
    for en in (True, False):
        body = prompt(row, en).plain
        assert "test" in body and "300 B" in body and "42 B" in body
        assert "hidden" not in body
