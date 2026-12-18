import unittest
from dataclasses import replace

from codexdeck.immutable import freeze_value
from codexdeck.models import NormalizedEvent
from codexdeck.state_machine import SessionStateMachine


class EventReuseTests(unittest.TestCase):
    def test_ingest_detaches_metadata_and_reuses_only_frozen_events(self):
        machine = SessionStateMachine(900)
        metadata = {"files": ["a"], "extra": {"count": 1}}
        raw = NormalizedEvent(1, "TOOL_RUNNING", "tool", metadata=metadata)
        machine.ingest("session", [raw])
        metadata["files"].append("b")
        metadata["extra"]["count"] = 2
        first = freeze_value(machine.events["session"])[0]
        self.assertEqual(first.metadata["files"], ("a",))
        self.assertEqual(first.metadata["extra"]["count"], 1)
        with self.assertRaises(TypeError):
            first.metadata["extra"]["count"] = 3
        changed = replace(first, timestamp=2, source_id="next", metadata=metadata)
        self.assertFalse(changed.is_published)
        machine.ingest("session", [changed])
        published = freeze_value(machine.events["session"])
        self.assertIs(first, published[0])
        self.assertEqual(published[1].metadata["files"], ("a", "b"))

    def test_frozen_records_share_only_recursively_immutable_values(self):
        from dataclasses import dataclass

        from codexdeck.models import Confidence, Provenance

        @dataclass(frozen=True)
        class Record:
            evidence: tuple[object, ...]

        stable = Provenance("fixture", Confidence.HIGH)
        safe = Record((stable, ("read", "only")))
        self.assertIs(freeze_value(safe), safe)
        pending = ["first"]
        other = {"value": [1]}
        raw = Record((stable, pending, other))
        published = freeze_value(raw)
        self.assertIsNot(published, raw)
        self.assertIs(published.evidence[0], stable)
        pending.append("second")
        other["value"].append(2)
        self.assertEqual(published.evidence[1:], (("first",), {"value": (1,)}))
        self.assertIs(freeze_value(published), published)
