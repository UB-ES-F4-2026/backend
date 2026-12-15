"""Regles pures de compleció i confirmació explícita d'operació externa."""

import unittest
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from pydantic import ValidationError
from app.core.acquisitions import (
    ensure_completable,
    reserved_amounts,
    AcquisitionAlreadyCompleted,
    AcquisitionNotPending,
    InconsistentAcquisition,
)
from app.models.opportunity import OpportunityStatus
from app.schemas.acquisition import AcquisitionComplete

NOW = datetime.now(UTC)


def opportunity(**changes):
    values = dict(
        status=OpportunityStatus.PUBLISHED,
        committed_cents=100,
        target_amount_cents=100,
        deadline=NOW - timedelta(days=1),
        date_closed=None,
        acquisition_completed_at=None,
    )
    return SimpleNamespace(**(values | changes))


def commitment(**changes):
    return SimpleNamespace(
        **(
            dict(
                user_id=1,
                amount_cents=50,
                retired_at=None,
                completed_at=None,
                is_initial=False,
            )
            | changes
        )
    )


class CompletionRulesTest(unittest.TestCase):
    def test_requires_a_strict_explicit_confirmation(self):
        self.assertTrue(
            AcquisitionComplete(
                external_operation_confirmed=True
            ).external_operation_confirmed
        )
        for body in (
            {},
            {"external_operation_confirmed": False},
            {"external_operation_confirmed": 1},
            {"external_operation_confirmed": "true"},
            {"external_operation_confirmed": True, "amount_cents": 100},
        ):
            with self.subTest(body=body), self.assertRaises(ValidationError):
                AcquisitionComplete(**body)

    def test_funded_is_valid_even_after_deadline_or_above_target(self):
        for amount in (100, 101):
            ensure_completable(opportunity(committed_cents=amount), NOW)

    def test_completed_is_reported_before_any_other_state(self):
        with self.assertRaises(AcquisitionAlreadyCompleted):
            ensure_completable(
                opportunity(
                    acquisition_completed_at=NOW, status=OpportunityStatus.CLOSED
                ),
                NOW,
            )

    def test_unfunded_and_non_public_are_rejected(self):
        cases = [
            dict(committed_cents=99),
            dict(status=OpportunityStatus.DRAFT),
            dict(status=OpportunityStatus.REJECTED),
            dict(status=OpportunityStatus.CLOSED, date_closed=NOW),
        ]
        for case in cases:
            with self.subTest(case=case), self.assertRaises(AcquisitionNotPending):
                ensure_completable(opportunity(**case), NOW)

    def test_totals_group_each_investor_include_initial_and_ignore_retired(self):
        rows = [
            commitment(is_initial=True),
            commitment(),
            commitment(user_id=2, amount_cents=20),
            commitment(amount_cents=999, retired_at=NOW),
        ]
        self.assertEqual(reserved_amounts(rows, 120), {1: 100, 2: 20})

    def test_inconsistent_commitments_are_rejected(self):
        for rows, total in (
            ([], 100),
            ([commitment()], 51),
            ([commitment(completed_at=NOW)], 50),
            ([commitment(amount_cents=0)], 0),
        ):
            with self.subTest(rows=rows), self.assertRaises(InconsistentAcquisition):
                reserved_amounts(rows, total)
