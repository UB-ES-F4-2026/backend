"""Forma dels esdeveniments de Stripe que acrediten un wallet."""
from typing import Annotated, Any

from pydantic import BaseModel, Field, field_validator, model_validator

from app.schemas.wallet import MAX_SAFE_CENTS

MIN_DEPOSIT_CENTS = 50
# `users.id` és un INTEGER de PostgreSQL.
MAX_USER_ID = 2**31 - 1

# Es desa en un VARCHAR(255), i PostgreSQL no admet el caràcter NUL.
StripeId = Annotated[str, Field(min_length=1, max_length=255, pattern=r"^[^\x00]+$")]


class PaymentMetadata(BaseModel):
    user_id: Annotated[int, Field(ge=1, le=MAX_USER_ID)]


class ConfirmedPaymentIntent(BaseModel):
    id: StripeId
    amount_received: int | None = None
    amount: int | None = None
    currency: str
    metadata: PaymentMetadata

    @property
    def amount_cents(self) -> int:
        return self.amount_received or self.amount or 0

    @field_validator("currency")
    @classmethod
    def require_euro(cls, value: str) -> str:
        normalized = value.lower()
        if normalized != "eur":
            raise ValueError("Currency must be eur")
        return normalized

    @model_validator(mode="after")
    def require_valid_amount(self) -> "ConfirmedPaymentIntent":
        if not MIN_DEPOSIT_CENTS <= self.amount_cents <= MAX_SAFE_CENTS:
            raise ValueError("Amount out of range")
        return self


class PaymentEventData(BaseModel):
    object: ConfirmedPaymentIntent


class PaymentSucceededEvent(BaseModel):
    """`payment_intent.succeeded`, només amb els camps que necessita l'ingrés."""

    id: StripeId
    data: PaymentEventData


def event_references(event: dict[str, Any]) -> tuple[Any, Any]:
    """Identificadors de l'esdeveniment i del pagament, encara que no sigui vàlid.

    Serveixen per localitzar a Stripe un pagament rebutjat; no estan validats.
    """
    data = event.get("data")
    payment_intent = data.get("object") if isinstance(data, dict) else None
    payment_intent_id = (
        payment_intent.get("id") if isinstance(payment_intent, dict) else None
    )
    return event.get("id"), payment_intent_id
