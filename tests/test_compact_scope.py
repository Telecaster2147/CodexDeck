import json
import unittest

from codexdeck.models import NetworkEvidence, NormalizedEvent
from codexdeck.state_machine import SessionStateMachine
from tests.test_domain_events import process


def usage(timestamp=10, scope="total", **metadata):
    metadata.setdefault("context_tokens", 120)
    metadata.update(auto_compact_token_limit=100, auto_compact_token_limit_scope=scope)
    return NormalizedEvent(timestamp, "TOKEN_USAGE", "tokens", metadata=metadata)


class CompactScopeTests(unittest.TestCase):
    def test_only_comparable_context_predicts_compaction(self) -> None:
        for scope in ("total", "", "body_after_prefix", "unknown"):
            with self.subTest(scope=scope):
                machine = SessionStateMachine(900)
                machine.ingest("key", [usage(scope=scope)])
                state = machine.derive("key", process(), NetworkEvidence(), 11)
                self.assertEqual(state.observation.auto_compact_expected, scope in ("", "total"))
                self.assertEqual(state.token_used, 120)
                self.assertFalse(state.compactions)

    def test_legacy_context_uses_last_input_only(self) -> None:
        info = {"total_usage": {"input_tokens": 300}}
        for last in ({}, {"input_tokens": 0}, {"input_tokens": 42}):
            info["last_usage"] = last
            event = NormalizedEvent(1, "TOKEN_USAGE", "tokens", detail=json.dumps(info))
            summary = SessionStateMachine._token_summary(event)
            self.assertEqual(summary.context_tokens, last.get("input_tokens"))

    def test_session_total_is_not_context(self) -> None:
        machine = SessionStateMachine(900)
        machine.ingest("key", [usage(context_tokens=None, total_usage={"total_tokens": 300})])
        state = machine.derive("key", process(), NetworkEvidence(), 11)
        self.assertEqual(state.token_used, 300)
        self.assertFalse(state.observation.auto_compact_expected)

    def test_new_context_invalidates_old_prediction_until_fresh_counts(self) -> None:
        for kind in ("COMPACT_COMPLETED", "MODEL_CONFIG"):
            with self.subTest(kind=kind):
                machine = SessionStateMachine(900)
                machine.ingest("key", [usage(), NormalizedEvent(11, kind, "updated")])
                old = machine.derive("key", process(), NetworkEvidence(), 12)
                self.assertFalse(old.observation.auto_compact_expected)
                machine.ingest("key", [usage(13)])
                new = machine.derive("key", process(), NetworkEvidence(), 14)
                self.assertTrue(new.observation.auto_compact_expected)
                self.assertFalse(old.observation.auto_compact_expected)

    def test_compaction_history_keeps_an_explicit_zero_count(self) -> None:
        machine = SessionStateMachine(900)
        machine.ingest("key", [
            NormalizedEvent(9, "COMPACT_REQUESTED", "request", metadata={"context_tokens": 24}),
            NormalizedEvent(10, "COMPACTING", "start", metadata={"context_tokens": 0}),
        ])
        summary = machine.derive("key", process(), NetworkEvidence(), 12).compactions[-1]
        self.assertEqual(summary.context_tokens, 0)

    def test_activity_never_subtracts_context_from_a_different_scope(self) -> None:
        from codexdeck.presentation.tui.activity import _timeline_line
        from tests.test_tui import render_plain

        for scope in ("total", "body_after_prefix", "unknown"):
            event = NormalizedEvent(1, "COMPACTING", "start", metadata={
                "context_tokens": 100, "context_window": 300,
                "auto_compact_token_limit": 250, "auto_compact_token_limit_scope": scope,
            })
            for language in ("zh", "en"):
                with self.subTest(language=language, scope=scope):
                    line = render_plain(_timeline_line(event, language=language))
                    self.assertIn("100 / 300", line)
                    self.assertIn("250", line)
                    self.assertEqual("150" in line, scope == "total")

    def test_fallback_scope_and_trimmed_history_do_not_invent_remaining_tokens(self) -> None:
        from codexdeck.models import CompactionSummary
        from codexdeck.presentation.tui.activity import (
            _timeline_line,
            _timeline_signature,
            timeline_entries,
        )
        from tests.test_tui import make_snapshot, render_plain

        session = make_snapshot(1).sessions[0]
        session.events = [NormalizedEvent(2, "COMPACTING", "start", metadata={"context_tokens": 10})]
        session.compactions = [CompactionSummary(
            started_at=1, context_tokens=10, auto_compact_token_limit=200,
        )]
        old, live = timeline_entries(session, 100, auto_compact_token_limit_scope="body_after_prefix")
        self.assertIn("200", render_plain(_timeline_line(old)))
        self.assertNotIn("190", render_plain(_timeline_line(old)))
        self.assertNotIn("90", render_plain(_timeline_line(live)))
        _, total = timeline_entries(session, 100, auto_compact_token_limit_scope="total")
        self.assertIn("90", render_plain(_timeline_line(total)))
        self.assertNotEqual(_timeline_signature(total), _timeline_signature(live))
        self.assertEqual(session.events[0].metadata, {"context_tokens": 10})
