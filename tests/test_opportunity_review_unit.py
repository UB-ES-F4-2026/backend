"""Regla de la revisió d'oportunitats (US07.1): quan es pot registrar una decisió."""
import unittest
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from app.core.opportunity_review import ReviewConflictCode, ReviewDecision, review_conflict
from app.models.opportunity import OpportunityStatus

NOW = datetime(2026, 12, 14, 10, 0, tzinfo=UTC)


def proposal(**changes) -> SimpleNamespace:
    """Una proposta pendent, a la versió 1 i amb el termini d'aquí a un mes."""
    values = {
        "status": OpportunityStatus.DRAFT,
        "version": 1,
        "deadline": NOW + timedelta(days=30),
        "committed_cents": 0,
        "target_amount_cents": 100_000,
        "date_closed": None,
    }
    values.update(changes)
    return SimpleNamespace(**values)


class ReviewConflictTest(unittest.TestCase):
    def test_a_pending_proposal_at_the_same_version_can_be_approved_or_rejected(self):
        for decision in ReviewDecision:
            with self.subTest(decision=decision):
                self.assertIsNone(review_conflict(proposal(), decision, 1, NOW))

    def test_every_status_other_than_pending_is_not_pending(self):
        for status in (
            OpportunityStatus.PUBLISHED,
            OpportunityStatus.REJECTED,
            OpportunityStatus.CANCELLED,
            OpportunityStatus.CLOSED,
        ):
            for decision in ReviewDecision:
                with self.subTest(status=status, decision=decision):
                    self.assertEqual(
                        review_conflict(proposal(status=status), decision, 1, NOW),
                        ReviewConflictCode.NOT_PENDING,
                    )

    def test_another_version_is_a_change(self):
        for version in (2, 3):
            for decision in ReviewDecision:
                with self.subTest(version=version, decision=decision):
                    self.assertEqual(
                        review_conflict(proposal(version=version), decision, 1, NOW),
                        ReviewConflictCode.OPPORTUNITY_CHANGED,
                    )

    def test_the_deadline_only_blocks_approvals_from_the_instant_it_is_reached(self):
        cases = (
            (timedelta(seconds=1), None),
            (timedelta(0), ReviewConflictCode.DEADLINE_PASSED),
            (-timedelta(days=1), ReviewConflictCode.DEADLINE_PASSED),
        )
        for offset, expected in cases:
            with self.subTest(offset=offset):
                expired = proposal(deadline=NOW + offset)
                self.assertEqual(
                    review_conflict(expired, ReviewDecision.APPROVE, 1, NOW), expected
                )
                # Rebutjar-la sempre es pot.
                self.assertIsNone(review_conflict(expired, ReviewDecision.REJECT, 1, NOW))

    def test_not_pending_prevails_over_a_change_and_a_change_over_the_deadline(self):
        expired = NOW - timedelta(days=1)
        self.assertEqual(
            review_conflict(
                proposal(status=OpportunityStatus.CANCELLED, version=2, deadline=expired),
                ReviewDecision.APPROVE, 1, NOW,
            ),
            ReviewConflictCode.NOT_PENDING,
        )
        self.assertEqual(
            review_conflict(
                proposal(version=2, deadline=expired), ReviewDecision.APPROVE, 1, NOW
            ),
            ReviewConflictCode.OPPORTUNITY_CHANGED,
        )


if __name__ == "__main__":
    unittest.main()
