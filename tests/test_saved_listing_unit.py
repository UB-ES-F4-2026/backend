"""Estats de les targetes de catàleg i guardades sense base de dades."""
import unittest
from datetime import UTC, datetime, timedelta

from app.schemas.opportunity import OpportunityRead


class SavedCardStatusTest(unittest.TestCase):
    def card(self, **changes):
        now = datetime.now(UTC)
        values = dict(id=1, user_id=1, type='real_estate', status='published',
                      title='Prova', description='Descripció', location='Girona',
                      cover_image_url=None, target_amount_cents=100, committed_cents=0,
                      deadline=now+timedelta(days=1), date_published=now,
                      date_closed=None, created_at=now, updated_at=now)
        values.update(changes)
        return OpportunityRead(**values).model_dump(mode='json')['funding_status']

    def test_current_state_prioritizes_closure_and_funding_before_deadline(self):
        past = datetime.now(UTC)-timedelta(days=1)
        for changes, expected in (
            ({}, 'in_funding'),
            ({'deadline': past}, 'expired'),
            ({'deadline': past, 'committed_cents': 100}, 'funded'),
            ({'committed_cents': 101}, 'funded'),
            ({'status': 'closed', 'date_closed': past, 'committed_cents': 100}, 'closed'),
            ({'status': 'draft'}, 'pending_review'),
            ({'status': 'rejected'}, 'rejected'),
        ):
            with self.subTest(expected=expected):
                self.assertEqual(self.card(**changes), expected)
