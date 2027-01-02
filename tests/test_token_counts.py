import json
import unittest

from codexdeck.codex.rollout import _token_context
from codexdeck.models import NetworkEvidence, NormalizedEvent
from codexdeck.state_machine import SessionStateMachine
from tests.test_domain_events import normalized, process


class TokenCountTests(unittest.TestCase):
    def test_canonical_counts_survive_aliases_and_legacy_detail(self) -> None:
        aliases = {"cached_tokens": 17, "reasoning_tokens": 4}
        for value in (0, 8, None, False, -1, 2.7, "12"):
            counts = {"cached_input_tokens": value, "reasoning_output_tokens": value}
            info = {"last_token_usage": counts, "total_token_usage": {**counts, **aliases}}
            for event in (
                normalized(1, "token_count", "current", info=info)[0],
                NormalizedEvent(1, "TOKEN_USAGE", "tokens", detail=json.dumps(info)),
            ):
                for cumulative in (False, True):
                    with self.subTest(value=value, source=event.source, cumulative=cumulative):
                        usage = SessionStateMachine._token_summary(event, cumulative=cumulative)
                        expected = value if type(value) is int and value >= 0 else None
                        self.assertEqual(usage.cached_input_tokens, expected)
                        self.assertEqual(usage.reasoning_output_tokens, expected)

    def test_alias_only_and_missing_counts_are_distinct(self) -> None:
        info = {
            "last_usage": {"cached_tokens": 0, "reasoning_tokens": 3},
            "total_usage": {"total_tokens": 42},
        }
        event = normalized(1, "token_count", "tokens", info=info)[0]
        last = SessionStateMachine._token_summary(event)
        total = SessionStateMachine._token_summary(event, cumulative=True)
        self.assertEqual((last.cached_input_tokens, last.reasoning_output_tokens), (0, 3))
        self.assertEqual(total.total_tokens, 42)
        self.assertIsNone(total.cached_input_tokens)
        self.assertIsNone(total.reasoning_output_tokens)

    def test_context_only_snapshot_preserves_zero(self) -> None:
        event = normalized(1, "token_count", "tokens", info={"context_tokens": 0})[0]
        self.assertEqual(SessionStateMachine._token_summary(event).context_tokens, 0)

    def test_zero_context_survives_rollout_and_snapshot(self) -> None:
        info = {
            "last_usage": {"input_tokens": 24, "total_tokens": 30},
            "context_tokens": 0,
            "model_context_window": 100,
        }
        self.assertEqual(_token_context({"info": info}), (0, 100))
        machine = SessionStateMachine(900)
        machine.ingest("key", normalized(1, "token_count", "tokens", info=info))
        state = machine.derive("key", process(), NetworkEvidence(), 2)
        self.assertEqual(state.token_used, 0)
        self.assertEqual(state.token_usage.context_percent, 0.0)
