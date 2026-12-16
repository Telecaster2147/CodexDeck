import json
from uuid import UUID

import pytest
from test_session_deletion_guards import row, shared_homes, update
from test_sessions import CHILD, MAIN, OLD
from test_sessions import sessions as sessions

from codexdeck_management import sessions as api

DIRECT, NESTED = (str(UUID(int=i)) for i in (4, 5))


@pytest.fixture
def reviews(tmp_path, sessions):
    homes = shared_homes(tmp_path)
    for tid, parent in ((DIRECT, MAIN), (NESTED, CHILD)):
        path = homes[0] / "sessions" / f"rollout-{tid}.jsonl"
        source = {"subagent": {"other": "guardian"}}
        path.write_text(json.dumps({"type": "session_meta", "payload": {
            "id": tid, "parent_thread_id": parent, "source": source}}) + "\n")
        for home in homes:
            update(home, "INSERT INTO threads VALUES(?,?,1,?,'guardian_review',0,'openai',NULL)",
                   (tid, str(path), json.dumps(source, separators=(",", ":"))))
    return homes


@pytest.mark.parametrize("command", ["prune", "prune-reviews"])
def test_review_removal_does_not_delete_owners(reviews, command, capsys):
    assert api.main([command, "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    scope = data.get("libraries", [data])[0]
    assert {item["id"] for item in scope["targets"]} == (
        {DIRECT, NESTED, OLD} if command == "prune" else {DIRECT, NESTED})
    assert api.main([command, "-e"]) == 0
    for home in reviews:
        assert row(home, CHILD) and not row(home, DIRECT) and not row(home, NESTED)
        assert (home / "sessions" / f"rollout-{CHILD}.jsonl").exists()
        assert not (home / "sessions" / f"rollout-{NESTED}.jsonl").exists()
    assert row(reviews[0], MAIN)


@pytest.mark.parametrize("target", ["--all", MAIN])
def test_subagent_prune_includes_only_its_reviews(reviews, target, capsys):
    args = ["prune-subagents", target]
    assert api.main([*args, "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    scope = data.get("libraries", [data])[0]
    assert {item["id"] for item in scope["targets"]} == {CHILD, NESTED}
    assert api.main([*args, "-e"]) == 0
    for home in reviews:
        assert not row(home, CHILD) and not row(home, NESTED)
        assert row(home, DIRECT) and row(home, OLD)
    assert row(reviews[0], MAIN)


@pytest.mark.parametrize("change", ["extra-parent", "conflict", "new-review", "dependent"])
def test_unapproved_cascade_never_removes_the_owner(reviews, change):
    first, second = reviews
    args = api.parse_command(["prune-subagents", MAIN, "--json"])
    _, records, _, _ = api.load_sessions(first)
    child = next(item for item in records if item.id == CHILD)
    approved = api.filter_shared_targets(args, [child])
    assert len(approved) == 2
    if change == "extra-parent":
        update(second, "INSERT INTO thread_spawn_edges VALUES(?,?)", (OLD, CHILD))
    elif change == "conflict":
        update(second, "UPDATE threads SET rollout_path='/outside' WHERE id=?", (NESTED,))
    elif change == "new-review":
        update(second, "UPDATE threads SET thread_source='user' WHERE id=?", (NESTED,))
    else:
        update(second, "INSERT INTO thread_spawn_edges VALUES(?,?)", (CHILD, OLD))
    with pytest.raises(RuntimeError, match="变化"):
        api.recheck_deletion(args, approved)
    assert not api.filter_shared_targets(args, [child])
    assert row(first, CHILD) and row(second, NESTED)


def test_f4_preview_and_execution_share_review_scope(reviews, monkeypatch):
    from codexdeck_management import maintenance_backend as backend

    monkeypatch.setenv("CODEX_AUTO_DIR", str(reviews[0].parent / "auto"))
    plans = backend.preview([{"op": "prune-subagents", "all": True}])
    assert plans[0]["estimate"]["target_count"] == 2
    assert not plans[0]["issues"]
    result = backend.execute(plans)
    assert result[0]["state"] == "已完成", result
    assert not result[0]["result"]["remaining_confirmed_targets"]
    assert row(reviews[0], MAIN) and row(reviews[0], DIRECT)


def test_cli_and_panel_describe_the_review_count(reviews, capsys):
    from codexdeck_management import maintenance, maintenance_backend

    assert api.main(["prune-subagents", "--all"]) == 0
    output = capsys.readouterr().out
    assert "含附属 Guardian Review 1 条" in output and "2 条待清理" in output
    for step in ({"op": "prune-subagents", "all": True},
                 {"op": "prune-subagents", "thread": MAIN}):
        plan = maintenance_backend.preview([step])[0]
        assert "含附属 Guardian Review 1 条" in maintenance.describe(plan)
        assert NESTED in maintenance.describe(plan) and DIRECT not in maintenance.describe(plan)


def test_cli_compacts_repeated_reasons_but_json_keeps_ids(reviews, capsys):
    for tid in (DIRECT, NESTED):
        update(reviews[1], "UPDATE threads SET rollout_path='/external' WHERE id=?", (tid,))
    assert api.main(["prune-reviews"]) == 0
    output = capsys.readouterr().out
    assert output.count("跳过 2 条") == 1 and "活跃 subagent" not in output
    assert api.main(["prune-reviews", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    scope = data.get("libraries", [data])[0]
    assert set(scope["skipped_shared"]) == {DIRECT, NESTED}


def test_second_prune_is_empty_and_does_not_touch_main_reviews(reviews, capsys):
    assert api.main(["prune-subagents", MAIN, "-e"]) == 0
    capsys.readouterr()
    for target in (MAIN, "--all"):
        assert api.main(["prune-subagents", target, "--json"]) == 0
        assert json.loads(capsys.readouterr().out)["target_count"] == 0
    assert all(row(home, DIRECT) for home in reviews)
