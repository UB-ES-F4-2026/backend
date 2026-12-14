"""La compleció deixa de generar activitat sense canviar l'estat editorial."""

import unittest
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from app.core.moderation import ModerationActivity, activity_of
from app.models.opportunity import OpportunityStatus


class AcquisitionStatusTest(unittest.TestCase):
    def test_completed_and_pending_classification(self):
        now = datetime.now(UTC)
        for completed in (None, now):
            for past in (False, True):
                with self.subTest(completed=completed, past=past):
                    opportunity = SimpleNamespace(
                        status=OpportunityStatus.PUBLISHED,
                        committed_cents=100,
                        target_amount_cents=100,
                        date_closed=None,
                        deadline=now + timedelta(days=-1 if past else 1),
                        acquisition_completed_at=completed,
                    )
                    self.assertEqual(
                        activity_of(opportunity, now),
                        None if completed else ModerationActivity.PENDING_ACQUISITION,
                    )
