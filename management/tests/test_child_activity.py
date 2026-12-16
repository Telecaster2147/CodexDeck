from codex_auto.child_activity import ChildActivity


def turn(activity, phase, child="child", turn_id="turn"):
    activity.observe({"method": f"turn/{phase}", "params": {
        "threadId": child, "turn": {"id": turn_id, "text": "private"}}})


def collab(activity, phase, tool="wait", sender="parent", status="completed",
           child_status="completed"):
    activity.observe({"method": f"item/{phase}", "params": {"threadId": sender, "item": {
        "type": "collabAgentToolCall", "senderThreadId": sender, "id": "call",
        "receiverThreadIds": ["child"], "tool": tool, "status": status,
        "agentsStates": {"child": {"status": child_status, "message": "private"}},
        "prompt": "private"}}})


def test_delivery_requires_observed_spawn_wait_and_exact_completed_turn():
    activity = ChildActivity()
    collab(activity, "completed", "spawnAgent")
    turn(activity, "started")
    collab(activity, "started")
    turn(activity, "completed")
    assert activity.snapshot() == (frozenset({("child", "turn")}), frozenset())
    collab(activity, "completed")
    assert activity.snapshot() == (frozenset({("child", "turn")}),
                                   frozenset({("child", "turn")}))
    assert "private" not in repr(vars(activity))


def test_missing_or_wrong_parent_and_unsuccessful_wait_do_not_prove_delivery():
    for variant in ("no-spawn", "wrong-parent", "failed", "running", "no-start"):
        activity = ChildActivity()
        if variant != "no-spawn":
            collab(activity, "completed", "spawnAgent")
        turn(activity, "started")
        turn(activity, "completed")
        sender = "other" if variant == "wrong-parent" else "parent"
        if variant != "no-start":
            collab(activity, "started", sender=sender)
        collab(activity, "completed", sender=sender,
               status="failed" if variant == "failed" else "completed",
               child_status="running" if variant == "running" else "completed")
        assert not activity.snapshot()[1]


def test_new_turn_during_wait_prevents_attributing_old_result():
    activity = ChildActivity()
    collab(activity, "completed", "spawnAgent")
    turn(activity, "started")
    collab(activity, "started")
    turn(activity, "started", turn_id="new")
    turn(activity, "completed")
    collab(activity, "completed")
    assert not activity.snapshot()[1]


def test_malformed_events_and_retention_are_bounded():
    activity = ChildActivity()
    for message in ({}, {"params": []}, {"params": {"threadId": []}},
                    {"method": "turn/started", "params": {"threadId": "child", "turn": []}}):
        activity.observe(message)
    assert activity.snapshot() == (frozenset(), frozenset())
    for index in range(activity.LIMIT + 3):
        turn(activity, "started", child=f"child-{index}")
    observed, delivered = activity.snapshot()
    assert len(observed) == activity.LIMIT
    assert ("child-0", "turn") not in observed
    assert not delivered
    assert all(len(value) <= activity.LIMIT for value in vars(activity).values() if isinstance(value, dict))


def test_parent_turn_boundary_forgets_old_results_but_keeps_unfinished_work():
    activity = ChildActivity()
    turn(activity, "started", "finished")
    turn(activity, "completed", "finished")
    turn(activity, "started", "working")
    activity.start_main_turn()
    assert activity.snapshot()[0] == {("working", "turn")}
    turn(activity, "started", "working", "replacement")
    assert activity.snapshot()[0] == {("working", "replacement")}
