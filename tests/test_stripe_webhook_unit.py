"""Validació pura dels esdeveniments de pagament de Stripe."""
import unittest

from pydantic import ValidationError

from app.schemas.stripe_webhook import (
    MAX_USER_ID,
    PaymentSucceededEvent,
    event_references,
)
from app.schemas.wallet import MAX_SAFE_CENTS


def event(*, event_id="evt_1", user_id="7", **payment_intent_changes) -> dict:
    payment_intent = {
        "id": "pi_1",
        "amount": 5_000,
        "amount_received": 5_000,
        "currency": "eur",
        "metadata": {"user_id": user_id},
    }
    payment_intent.update(payment_intent_changes)
    return {"id": event_id, "data": {"object": payment_intent}}


class PaymentSucceededEventTest(unittest.TestCase):
    def payment(self, **changes):
        return PaymentSucceededEvent.model_validate(event(**changes)).data.object

    def assert_invalid(self, **changes):
        with self.assertRaises(ValidationError):
            PaymentSucceededEvent.model_validate(event(**changes))

    def test_reads_the_fields_of_a_confirmed_payment(self):
        parsed = PaymentSucceededEvent.model_validate(event())

        self.assertEqual(parsed.id, "evt_1")
        payment = parsed.data.object
        self.assertEqual(payment.id, "pi_1")
        self.assertEqual(payment.metadata.user_id, 7)
        self.assertEqual((payment.amount_cents, payment.currency), (5_000, "eur"))

    def test_amount_limits(self):
        for amount in (50, MAX_SAFE_CENTS):
            with self.subTest(amount):
                self.assertEqual(self.payment(amount_received=amount).amount_cents, amount)
        for amount in (
            -50, 49, MAX_SAFE_CENTS + 1, 5_000.9, float("inf"), float("nan"), "abc", [5_000]
        ):
            with self.subTest(amount):
                self.assert_invalid(amount_received=amount)

    def test_received_amount_takes_precedence_over_the_requested_one(self):
        self.assertEqual(self.payment(amount_received=4_000).amount_cents, 4_000)
        self.assertEqual(self.payment(amount_received=None).amount_cents, 5_000)
        self.assert_invalid(amount_received=None, amount=None)

    def test_user_id_limits(self):
        for user_id in ("1", str(MAX_USER_ID)):
            with self.subTest(user_id):
                self.assertEqual(self.payment(user_id=user_id).metadata.user_id, int(user_id))
        for user_id in ("0", "-1", str(MAX_USER_ID + 1), "", "abc", 7.5, None):
            with self.subTest(user_id):
                self.assert_invalid(user_id=user_id)

    def test_identifier_limits(self):
        longest = "e" * 255
        self.assertEqual(self.payment(id=longest).id, longest)
        self.assertEqual(
            PaymentSucceededEvent.model_validate(event(event_id=longest)).id, longest
        )
        for value in ("", "e" * 256, "e\0", "\ud800", 5, ["e"], {"a": 1}, None):
            with self.subTest(repr(value)[:20]):
                self.assert_invalid(event_id=value)
                self.assert_invalid(id=value)

    def test_only_euros_in_any_case(self):
        self.assertEqual(self.payment(currency="EUR").currency, "eur")
        for currency in ("usd", "", None, 5, ["eur"]):
            with self.subTest(currency):
                self.assert_invalid(currency=currency)


class EventReferencesTest(unittest.TestCase):
    def test_returns_the_identifiers_that_can_be_found(self):
        cases = [
            (event(), ("evt_1", "pi_1")),
            ({"id": "evt_1", "data": None}, ("evt_1", None)),
            ({"id": "evt_1", "data": {"object": []}}, ("evt_1", None)),
            ({}, (None, None)),
        ]
        for value, expected in cases:
            with self.subTest(value):
                self.assertEqual(event_references(value), expected)


if __name__ == "__main__":
    unittest.main()
