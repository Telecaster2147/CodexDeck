from codexdeck_management.views.maintenance_history_view import history_lines, recovery_lines


def test_pagination_preview_distinguishes_readable_sizes_and_free_pages():
    details = {
        "homes": [{"home": "fixture", "db": "history.db", "bytes": 4000, "free_bytes": 256,
                   "item_bytes": 180, "image_bytes": 100}],
        "threads": [{"thread": "abc", "copies": 2, "bytes": 180, "image_bytes": 100}],
        "item_bytes": 180, "image_bytes": 100,
    }
    preview = "\n".join(history_lines("history-stats", details, "en"))
    assert "Pagination records 180 B · Embedded image records 100 B" in preview
    assert "Free pages 256 B" in preview
    assert "abc · Copies 2" in preview


def test_prune_result_reports_commits_compaction_and_signed_reclaim():
    details = {
        "execute": True,
        "item_bytes": 200,
        "targets": [{"home": "fixture", "thread": "abc", "keep": "main", "bytes": 200,
                     "image_bytes": 120, "committed": True}],
        "compactions": [{"home": "fixture", "db": "history.db", "warning": "WAL busy", "saved_bytes": -32}],
        "saved_bytes": -32,
    }
    status = "\n".join(history_lines("prune-history", details, "en"))
    assert "Keep main · Committed" in status
    assert "Net disk space recovered -32 B · WAL busy" in status


def test_recovery_preview_reports_retained_ids_and_affected_homes():
    details = {
        "targets": [{"journal_home": "/source", "homes": ["/target"], "ids": ["abc"]}],
        "skipped_shared": {"/source": {"xxx": "fixture index changed"}},
    }
    preview = "\n".join(recovery_lines(details, "en"))
    assert "Deletion journal Home /source" in preview
    assert "Index Homes /target" in preview
    assert "Retained /source · xxx · fixture index changed" in preview
