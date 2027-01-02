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
