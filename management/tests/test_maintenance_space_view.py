import pytest

from codexdeck_management.maintenance import describe, status_text


def _preview(operation, details, lang):
    return describe({"step": {"op": operation}, "scope": [], "issues": [], "details": details}, lang)


@pytest.mark.parametrize("lang, files, estimate", [
    ("zh", "个文件", "预计回收"),
    ("en", "file(s)", "est. reclaim"),
])
def test_dedup_preview_shows_each_version(lang, files, estimate):
    details = {
        "targets": [
            {"path": f"/copy-{i}", "source": f"/original-{i}"} for i in range(3)
        ],
        "estimated_reclaim": 512,
        "versions": [
            {"version": "1.0", "files": 1, "estimated_reclaim": 512},
            {"version": "2.0", "files": 2, "estimated_reclaim": 0},
        ],
    }
    preview = _preview("dedup-installs", details, lang)
    assert f"1.0 · 1 {files} · {estimate} 512 B" in preview
    assert f"2.0 · 2 {files} · {estimate} 0 B" in preview
    assert "/copy-0 ← /original-0" in preview


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_vacuum_preview_reports_wal_and_status_reports_signed_net_and_target_error(lang):
    preview = _preview("vacuum", {"targets": [{
        "path": "/fixture/state.sqlite",
        "bytes": 512,
        "wal_bytes": 32,
        "estimated_reclaim": 64,
    }]}, lang)
    assert "512 B (WAL 32 B)" in preview
    report = status_text([{
        "op": "vacuum",
        "state": "部分完成或失败",
        "result": {"saved": -32, "failed": True, "targets": [
            {"path": "/fixture/state.sqlite", "error": "WAL busy"},
            {"path": "/fixture/history.sqlite"},
        ]},
    }], lang)
    assert "-32 B" in report
    assert "/fixture/state.sqlite · WAL busy" in report
    assert "/fixture/history.sqlite" not in report
