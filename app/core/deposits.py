"""Acreditacions atòmiques de pagaments Stripe confirmats."""
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.wallet import Wallet
from app.models.wallet_deposit import WalletDeposit

USER_FOREIGN_KEY = "fk_wallet_deposits_user_id_users"


class UnknownDepositUser(Exception):
    """El pagament és d'un usuari que no existeix; cal desfer la transacció."""


def credit_stripe_deposit(
    db: Session,
    *,
    stripe_event_id: str,
    stripe_payment_intent_id: str,
    user_id: int,
    amount_cents: int,
    currency: str,
) -> bool:
    """Registra i acredita un pagament una única vegada en la transacció rebuda."""
    try:
        deposit_id = db.scalar(
            insert(WalletDeposit)
            .values(
                stripe_event_id=stripe_event_id,
                stripe_payment_intent_id=stripe_payment_intent_id,
                user_id=user_id,
                amount_cents=amount_cents,
                currency=currency,
            )
            .on_conflict_do_nothing()
            .returning(WalletDeposit.id)
        )
    except IntegrityError as error:
        # `on_conflict_do_nothing` només absorbeix els duplicats, no la clau forana.
        if error.orig.diag.constraint_name == USER_FOREIGN_KEY:
            raise UnknownDepositUser from error
        raise
    if deposit_id is None:
        return False

    wallet = db.scalar(
        select(Wallet).where(Wallet.user_id == user_id).with_for_update()
    )
    if wallet is None:
        wallet = Wallet(user_id=user_id)
        db.add(wallet)
        db.flush()
        wallet = db.scalar(
            select(Wallet).where(Wallet.user_id == user_id).with_for_update()
        )

    if wallet is None:
        raise RuntimeError("Wallet could not be created")

    wallet.available_cents += amount_cents
    db.flush()
    return True
