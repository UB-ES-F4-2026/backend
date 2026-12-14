"""Gestors públics de webhooks per a integracions externes."""
import json
import logging
import os

import stripe
from fastapi import APIRouter, HTTPException, Request, status
from pydantic import ValidationError

from app.api.deps import DbSession
from app.core.deposits import UnknownDepositUser, credit_stripe_deposit
from app.schemas.stripe_webhook import PaymentSucceededEvent, event_references

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/webhooks", tags=["webhooks"])


def invalid_payment(reason: object, event: dict | None = None) -> HTTPException:
    """400 per a un esdeveniment ben signat que no es pot acreditar.

    Pot ser un pagament cobrat: el registre permet localitzar-lo a Stripe. `%r`
    escapa els identificadors, que encara poden ser qualsevol valor.
    """
    event_id, payment_intent_id = event_references(event or {})
    logger.error(
        "Stripe payment rejected: event=%.300r payment_intent=%.300r reason=%s",
        event_id,
        payment_intent_id,
        reason,
    )
    return HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="Invalid Stripe payment data",
    )


@router.post("/stripe")
async def stripe_webhook(request: Request, db: DbSession) -> dict[str, str]:
    """Acredita un wallet una sola vegada quan Stripe confirma el pagament."""
    webhook_secret = os.getenv("STRIPE_WEBHOOK_SECRET")
    if not webhook_secret:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Stripe webhook is not configured",
        )

    payload = await request.body()
    try:
        event = stripe.Webhook.construct_event(
            payload, request.headers.get("stripe-signature"), webhook_secret
        )
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid Stripe webhook payload",
        ) from None
    except stripe.error.SignatureVerificationError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid Stripe webhook signature",
        ) from None
    except AttributeError:
        # Amb la signatura ja verificada, la llibreria suposa que el cos és un objecte.
        if isinstance(json.loads(payload), dict):
            raise
        raise invalid_payment("body is not an object") from None

    if isinstance(event, stripe.StripeObject):
        event = event.to_dict()
    if event.get("type") != "payment_intent.succeeded":
        return {"status": "ignored"}

    try:
        payment_event = PaymentSucceededEvent.model_validate(event)
    except ValidationError as error:
        # Només el camp i el tipus d'error: els valors rebuts no van al registre.
        reason = [(detail["loc"], detail["type"]) for detail in error.errors()]
        raise invalid_payment(reason, event) from None

    payment_intent = payment_event.data.object
    try:
        credited = credit_stripe_deposit(
            db,
            stripe_event_id=payment_event.id,
            stripe_payment_intent_id=payment_intent.id,
            user_id=payment_intent.metadata.user_id,
            amount_cents=payment_intent.amount_cents,
            currency=payment_intent.currency,
        )
        db.commit()
    except UnknownDepositUser:
        db.rollback()
        raise invalid_payment("unknown user", event) from None
    except Exception:
        db.rollback()
        raise

    return {"status": "success" if credited else "already_processed"}
