from codexdeck_management.storage_status import REASONS, reason


def test_eligibility_labels_are_bilingual_and_bounded():
    for code, (zh, en) in REASONS.items():
        assert reason(code) == zh and reason(code, True) == en and zh != en
    assert reason("private") == "无法确认" and reason("private", True) == "Unavailable"
