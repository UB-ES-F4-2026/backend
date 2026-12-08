"""Regla pura de quan es pot retirar un compromís (US03.2)."""
import unittest
from datetime import UTC, datetime, timedelta

from app.core.commitments import (
    CommitmentAlreadyRetired,
    CommitmentNotRetirable,
    InitialContributionNotRetirable,
    ensure_retirable,
    is_retirable,
)
from app.core.funding import FundingStatus
from app.model_registry import load_models
from app.models.commitment import Commitment
from app.models.opportunity import Opportunity, OpportunityStatus

# Instanciar els models configura els mappers, que necessiten tots els models carregats.
load_models()

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
TARGET_CENTS = 100_000


def opportunity(**changes) -> Opportunity:
    """Una oportunitat publicada i en finançament, sense desar-la a la base de dades."""
    values = {
        "id": 1,
        "status": OpportunityStatus.PUBLISHED,
        "target_amount_cents": TARGET_CENTS,
        "committed_cents": 40_000,
        "deadline": NOW + timedelta(days=30),
        "date_published": NOW - timedelta(days=10),
        "date_closed": None,
    }
    values.update(changes)
    return Opportunity(**values)


def commitment(**changes) -> Commitment:
    """Un compromís vigent d'un inversor, sense desar-lo a la base de dades."""
    values = {
        "id": 7,
        "opportunity_id": 1,
        "user_id": 3,
        "amount_cents": 10_000,
        "is_initial": False,
        "retired_at": None,
    }
    values.update(changes)
    return Commitment(**values)


class EnsureRetirableTest(unittest.TestCase):
    def test_a_commitment_in_an_opportunity_in_funding_can_be_retired(self):
        ensure_retirable(commitment(), opportunity(), NOW)
        self.assertTrue(is_retirable(commitment(), opportunity(), NOW))

    def test_an_opportunity_one_cent_short_of_the_target_is_still_in_funding(self):
        almost = opportunity(committed_cents=TARGET_CENTS - 1)
        self.assertTrue(is_retirable(commitment(), almost, NOW))

    def test_out_of_funding_it_can_no_longer_be_retired(self):
        cases = {
            FundingStatus.FUNDED: {"committed_cents": TARGET_CENTS},
            # El termini és el límit: en el mateix instant ja ha vençut.
            FundingStatus.EXPIRED: {"deadline": NOW},
            FundingStatus.CLOSED: {"status": OpportunityStatus.CLOSED, "date_closed": NOW},
            FundingStatus.REJECTED: {"status": OpportunityStatus.REJECTED},
            FundingStatus.PENDING_REVIEW: {"status": OpportunityStatus.DRAFT},
        }
        for expected_status, changes in cases.items():
            with self.subTest(status=expected_status):
                with self.assertRaises(CommitmentNotRetirable) as raised:
                    ensure_retirable(commitment(), opportunity(**changes), NOW)
                self.assertEqual(raised.exception.status, expected_status)
                self.assertEqual(raised.exception.commitment_id, 7)
                self.assertFalse(is_retirable(commitment(), opportunity(**changes), NOW))

    def test_the_initial_contribution_of_the_promoter_can_never_be_retired(self):
        initial = commitment(is_initial=True)
        with self.assertRaises(InitialContributionNotRetirable):
            ensure_retirable(initial, opportunity(), NOW)
        self.assertFalse(is_retirable(initial, opportunity(), NOW))

    def test_a_completed_investment_cannot_be_retired_even_if_the_opportunity_changes(self):
        completed = commitment(completed_at=NOW)
        self.assertFalse(is_retirable(completed, opportunity(), NOW))

    def test_a_retired_commitment_cannot_be_retired_again(self):
        retired = commitment(retired_at=NOW - timedelta(minutes=1))
        with self.assertRaises(CommitmentAlreadyRetired):
            ensure_retirable(retired, opportunity(), NOW)
        self.assertFalse(is_retirable(retired, opportunity(), NOW))

    def test_an_already_retired_commitment_is_reported_first(self):
        # Ja retirat i, a més, inicial i en una oportunitat finançada: el motiu és la retirada.
        retired = commitment(retired_at=NOW, is_initial=True)
        with self.assertRaises(CommitmentAlreadyRetired):
            ensure_retirable(retired, opportunity(committed_cents=TARGET_CENTS), NOW)

    def test_the_initial_contribution_is_reported_before_the_funding_status(self):
        initial = commitment(is_initial=True)
        with self.assertRaises(InitialContributionNotRetirable):
            ensure_retirable(initial, opportunity(committed_cents=TARGET_CENTS), NOW)


if __name__ == "__main__":
    unittest.main()
