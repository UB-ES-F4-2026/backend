"""Regles pures del repartiment: inversions vigents, proporció i arrodoniment."""
import unittest
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

from pydantic import ValidationError

from app.core.distributions import (
    accepts_distributions,
    completed_investments,
    invested_amounts,
    split_proportionally,
)
from app.schemas.distribution import DistributionCreate
from app.schemas.wallet import MAX_SAFE_CENTS

NOW = datetime.now(UTC)
KEY = "6f1c2f0e-8f5b-4c62-9d0a-0d5c7a3f1b11"


def commitment(commitment_id, user_id, amount_cents, **changes):
    values = dict(
        id=commitment_id,
        user_id=user_id,
        amount_cents=amount_cents,
        created_at=NOW,
        completed_at=NOW,
        retired_at=None,
    )
    return SimpleNamespace(**(values | changes))


class CompletedInvestmentsTest(unittest.TestCase):
    """Inversions d'un sol compte agrupades per oportunitat (US08.3)."""

    def test_groups_the_contributions_of_each_opportunity_from_newest_to_oldest(self):
        later = NOW + timedelta(days=1)
        rows = [
            commitment(1, 10, 2_000, opportunity_id=7, created_at=NOW - timedelta(days=2)),
            commitment(2, 10, 900, opportunity_id=8, completed_at=later),
            commitment(3, 10, 3_000, opportunity_id=7, created_at=NOW - timedelta(days=1)),
            # Mateix instant que l'anterior: decideix l'identificador.
            commitment(4, 10, 500, opportunity_id=7, created_at=NOW - timedelta(days=1)),
        ]
        investments = completed_investments(rows)
        self.assertEqual(
            [
                (item.opportunity_id, item.invested_cents, [row.id for row in item.contributions])
                for item in investments
            ],
            # Primer la de l'adquisició completada més recent.
            [(8, 900, [2]), (7, 5_500, [4, 3, 1])],
        )
        self.assertEqual([item.completed_at for item in investments], [later, NOW])

    def test_invested_total_matches_the_one_used_to_distribute(self):
        rows = [
            commitment(1, 10, 2_000, opportunity_id=7),
            commitment(2, 10, 3_000, opportunity_id=7),
            commitment(3, 10, 900, opportunity_id=7, completed_at=None, retired_at=NOW),
        ]
        (investment,) = completed_investments(rows)
        self.assertEqual(invested_amounts(rows), {10: investment.invested_cents})

    def test_reserved_and_retired_commitments_are_not_investments(self):
        rows = [
            commitment(1, 10, 900, opportunity_id=7, completed_at=None),
            commitment(2, 10, 900, opportunity_id=8, completed_at=None, retired_at=NOW),
        ]
        self.assertEqual(completed_investments(rows), [])
        self.assertEqual(completed_investments([]), [])


class InvestedAmountsTest(unittest.TestCase):
    def test_groups_each_account_and_ignores_retired_and_uncompleted(self):
        rows = [
            commitment(1, 10, 2_000),
            commitment(2, 20, 5_000),
            commitment(3, 10, 3_000),
            commitment(4, 30, 900, completed_at=None, retired_at=NOW),
            commitment(5, 40, 800, completed_at=None),
        ]
        self.assertEqual(invested_amounts(rows), {10: 5_000, 20: 5_000})

    def test_accounts_are_ordered_by_their_oldest_completed_investment(self):
        rows = [
            commitment(1, 10, 100, completed_at=NOW + timedelta(days=1)),
            commitment(4, 20, 100),
            commitment(3, 30, 100),
            commitment(5, 40, 100, created_at=NOW - timedelta(hours=1)),
            # L'aportació més antiga del compte 20 es va retirar: no li dona prioritat.
            commitment(
                2, 20, 100, created_at=NOW - timedelta(days=9),
                completed_at=None, retired_at=NOW,
            ),
        ]
        self.assertEqual(list(invested_amounts(rows)), [40, 30, 20, 10])

    def test_without_completed_investments_there_is_nobody(self):
        self.assertEqual(invested_amounts([]), {})


class SplitProportionallyTest(unittest.TestCase):
    def test_exact_proportion_below_and_above_the_invested_capital(self):
        invested = {1: 20_000, 2: 50_000, 3: 30_000}
        for amount, expected in (
            (10_000, {1: 2_000, 2: 5_000, 3: 3_000}),
            (300_000, {1: 60_000, 2: 150_000, 3: 90_000}),
        ):
            with self.subTest(amount=amount):
                self.assertEqual(split_proportionally(amount, invested), expected)

    def test_leftover_cents_go_to_the_largest_remainders(self):
        # 100 entre 50/30/19 de 99: 50,505 / 30,303 / 19,191. Sobra 1 per al primer.
        self.assertEqual(
            split_proportionally(100, {1: 19, 2: 30, 3: 50}), {1: 19, 2: 30, 3: 51}
        )
        # 2 entre 3/3/2 de 8: 0,75 / 0,75 / 0,5. En sobren 2.
        self.assertEqual(split_proportionally(2, {1: 2, 2: 3, 3: 3}), {2: 1, 3: 1})

    def test_ties_favour_the_first_account_whatever_its_id(self):
        self.assertEqual(split_proportionally(100, {9: 1, 5: 1, 7: 1}), {9: 34, 5: 33, 7: 33})
        self.assertEqual(split_proportionally(101, {9: 1, 5: 1, 7: 1}), {9: 34, 5: 34, 7: 33})

    def test_zero_cent_shares_are_not_returned(self):
        self.assertEqual(split_proportionally(1, {1: 1, 2: 1, 3: 1}), {1: 1})
        self.assertEqual(split_proportionally(10, {1: 1, 2: 999_999}), {2: 10})

    def test_single_investor_receives_everything(self):
        self.assertEqual(split_proportionally(12_345, {1: 7}), {1: 12_345})

    def test_total_always_matches_and_no_share_is_off_by_a_cent(self):
        invested = {user_id: user_id * 7_919 + 13 for user_id in range(1, 38)}
        total = sum(invested.values())
        # Els imports màxims no perden precisió: un càlcul amb decimals fallaria.
        for amount in (1, 36, 37, 38, 99_999, 930_000, MAX_SAFE_CENTS):
            with self.subTest(amount=amount):
                shares = split_proportionally(amount, invested)
                self.assertEqual(sum(shares.values()), amount)
                for user_id, cents in invested.items():
                    floor = amount * cents // total
                    self.assertIn(shares.get(user_id, 0), (floor, floor + 1))

    def test_rejects_amounts_or_investments_that_cannot_be_split(self):
        for amount, invested in ((0, {1: 1}), (-1, {1: 1}), (10, {}), (10, {1: 0})):
            with self.subTest(amount=amount, invested=invested), self.assertRaises(ValueError):
                split_proportionally(amount, invested)


class DistributionRulesTest(unittest.TestCase):
    def test_only_completed_acquisitions_accept_distributions(self):
        for completed_at, expected in ((None, False), (NOW, True)):
            with self.subTest(completed_at=completed_at):
                opportunity = SimpleNamespace(acquisition_completed_at=completed_at)
                self.assertIs(accepts_distributions(opportunity), expected)

    def test_body_accepts_the_amount_limits(self):
        for amount in (1, MAX_SAFE_CENTS):
            with self.subTest(amount=amount):
                body = DistributionCreate(amount_cents=amount, idempotency_key=KEY)
                self.assertEqual((body.amount_cents, body.idempotency_key), (amount, UUID(KEY)))

    def test_body_rejects_invalid_amounts_and_keys(self):
        for body in (
            {"idempotency_key": KEY},
            {"amount_cents": 100},
            {"amount_cents": 100, "idempotency_key": None},
            {"amount_cents": 100, "idempotency_key": "una-clau"},
            *(
                {"amount_cents": amount, "idempotency_key": KEY}
                for amount in (0, -1, 1.5, 100.0, "100", True, None, MAX_SAFE_CENTS + 1)
            ),
        ):
            with self.subTest(body=body), self.assertRaises(ValidationError):
                DistributionCreate(**body)


if __name__ == "__main__":
    unittest.main()
