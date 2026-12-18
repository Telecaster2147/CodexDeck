from unittest import TestCase

from codexdeck.immutable import freeze_value
from codexdeck.models import NormalizedEvent
from codexdeck.presentation.tui.activity import _timeline_line
from tests.test_tui import render_plain


class PublishedPlanTests(TestCase):
    def test_plan_rendering_survives_published_tuple_conversion(self):
        event = NormalizedEvent(10.0, "PLAN_UPDATED", "Plan updated", metadata={
            "plan": [
                {"step": "Read inputs", "status": "completed"},
                {"step": "Refresh activity", "status": "in_progress"},
            ],
        })
        published = freeze_value(event)
        self.assertIsInstance(published.metadata["plan"], tuple)
        content = render_plain(_timeline_line(published, language="en"))
        self.assertIn("✓ Read inputs", content)
        self.assertIn("→ Refresh activity", content)
