"""Confirmació d'operacions externes: la transacció i el commit són de la ruta."""

from collections import defaultdict
from datetime import UTC, datetime
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.commitments import lock_opportunity
from app.core.funding import FundingStatus, funding_status
from app.core.wallet import lock_wallet
from app.models.commitment import Commitment
from app.models.opportunity import Opportunity


class AcquisitionError(Exception):
    """Conflicte esperat sense canvis parcials; la ruta fa rollback."""


class AcquisitionAlreadyCompleted(AcquisitionError):
    pass


class AcquisitionNotPending(AcquisitionError):
    pass


class InconsistentAcquisition(AcquisitionError):
    pass


def ensure_completable(opportunity: Opportunity, now: datetime) -> None:
    """Mateixa condició de finançament que pending_acquisition; duplicat primer."""
    if opportunity.acquisition_completed_at is not None:
        raise AcquisitionAlreadyCompleted("Acquisition already completed")
    if funding_status(opportunity, now) != FundingStatus.FUNDED:
        raise AcquisitionNotPending("Acquisition not pending")


def reserved_amounts(
    commitments: Sequence[Commitment], expected_total: int
) -> dict[int, int]:
    """Agrupa les reserves vigents per compte, sense comptar les retirades."""
    amounts: dict[int, int] = defaultdict(int)
    for commitment in commitments:
        if commitment.retired_at is not None:
            continue
        if commitment.completed_at is not None or commitment.amount_cents <= 0:
            raise InconsistentAcquisition("Inconsistent acquisition commitments")
        amounts[commitment.user_id] += commitment.amount_cents
    if not amounts or sum(amounts.values()) != expected_total:
        raise InconsistentAcquisition("Inconsistent acquisition commitments")
    return dict(amounts)


def complete_acquisition(db: Session, opportunity_id: int) -> tuple[Opportunity, int]:
    """Consumeix reserves i completa la inversió sense cap crida externa.

    Ordre global de bloqueig: oportunitat, wallets per user_id ascendent i
    compromisos per id. Totes les reserves i retirades també bloquegen primer
    l'oportunitat; el conjunt de compromisos no pot canviar durant l'operació.
    El saldo disponible i el capital finançat històric es conserven.
    """
    opportunity = lock_opportunity(db, opportunity_id)
    ensure_completable(opportunity, datetime.now(UTC))
    statement = (
        select(Commitment)
        .where(
            Commitment.opportunity_id == opportunity_id,
            Commitment.retired_at.is_(None),
        )
        .order_by(Commitment.id)
        .execution_options(populate_existing=True)
    )
    commitments = list(db.scalars(statement))
    amounts = reserved_amounts(commitments, opportunity.committed_cents)
    wallets = {}
    for user_id in sorted(amounts):
        wallet = lock_wallet(db, user_id)
        if wallet is None or wallet.committed_cents < amounts[user_id]:
            raise InconsistentAcquisition("Inconsistent reserved balance")
        wallets[user_id] = wallet
    commitments = list(db.scalars(statement.with_for_update()))
    if reserved_amounts(commitments, opportunity.committed_cents) != amounts:
        raise InconsistentAcquisition("Inconsistent acquisition commitments")
    now = datetime.now(UTC)
    for user_id, amount in amounts.items():
        wallets[user_id].committed_cents -= amount
    for commitment in commitments:
        commitment.completed_at = now
    opportunity.acquisition_completed_at = now
    db.flush()
    return opportunity, len(commitments)
