"""Regles de publicació per guardar oportunitats."""
import unittest

from app.core.saved_opportunities import can_save_opportunity
from app.models.opportunity import OpportunityStatus


class SavingRulesTest(unittest.TestCase):
    def test_only_published_opportunities_can_be_saved(self):
        for state in OpportunityStatus:
            with self.subTest(state=state):
                self.assertEqual(can_save_opportunity(state), state == OpportunityStatus.PUBLISHED)
