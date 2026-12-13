"""Repartir fons entre els inversors d'una oportunitat (US08.1).

Cap funció d'aquest mòdul fa `commit()`: la transacció és de qui les crida, que
també tradueix les excepcions a la resposta HTTP que li correspongui.
"""
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import BigInteger, cast, func, select
from sqlalchemy.orm import Session

from app.core.commitments import InsufficientFunds, WalletNotFound
from app.core.opportunity_editing import lock_own_opportunity
from app.core.wallet import lock_wallet
from app.models.commitment import Commitment
from app.models.distribution import Distribution, DistributionShare
from app.models.notification import Notification
from app.models.opportunity import Opportunity
from app.models.wallet import Wallet


class DistributionError(Exception):
    """El repartiment no s'ha pogut fer; no s'ha modificat cap dada."""


class AcquisitionNotCompleted(DistributionError):
    pass


class IdempotencyKeyReused(DistributionError):
    """La clau ja identifica un repartiment d'un altre import."""


@dataclass(frozen=True)
class DistributionResult:
    distribution: Distribution
    # Comptes amb inversions completades, també si els han correspost 0 cèntims.
    investors_count: int
    # Part que torna a l'entitat com a inversora; 0 si no hi ha invertit.
    promoter_share_cents: int
    wallet: Wallet


def accepts_distributions(opportunity: Opportunity) -> bool:
    """Només es reparteix quan les reserves ja són inversions completades (US07.2)."""
    return opportunity.acquisition_completed_at is not None


# Total repartit a l'oportunitat, 0 si encara no n'hi ha cap (US08.2). La suma de
# PostgreSQL és `numeric`: es torna a enter perquè l'API no hi posi decimals.
distributed_cents = (
    select(cast(func.coalesce(func.sum(Distribution.amount_cents), 0), BigInteger))
    .where(Distribution.opportunity_id == Opportunity.id)
    .correlate(Opportunity)
    .scalar_subquery()
)


def opportunity_distributions(db: Session, opportunity_id: int) -> list[Distribution]:
    """Repartiments d'una oportunitat, del més recent al més antic (US08.2)."""
    return list(
        db.scalars(
            select(Distribution)
            .where(Distribution.opportunity_id == opportunity_id)
            .order_by(Distribution.created_at.desc(), Distribution.id.desc())
        )
    )


def invested_amounts(commitments: Iterable[Commitment]) -> dict[int, int]:
    """Total invertit per compte, ordenat per la inversió completada més antiga.

    Les aportacions retirades o sense completar no compten. En completar una
    adquisició, totes les inversions reben la mateixa `completed_at`: l'ordre
    entre elles el decideix el moment en què es va fer cada aportació.
    """
    completed = [
        commitment
        for commitment in commitments
        if commitment.completed_at is not None and commitment.retired_at is None
    ]
    completed.sort(key=lambda item: (item.completed_at, item.created_at, item.id))
    amounts: dict[int, int] = {}
    for commitment in completed:
        amounts[commitment.user_id] = (
            amounts.get(commitment.user_id, 0) + commitment.amount_cents
        )
    return amounts


def split_proportionally(amount_cents: int, invested: Mapping[int, int]) -> dict[int, int]:
    """Part de cada compte; la suma és exactament `amount_cents`.

    Trunca cada part a cèntims i assigna els que sobren, d'un en un, als residus
    més grans. En cas d'empat té prioritat el primer compte de `invested`, que
    ha d'arribar en l'ordre d'`invested_amounts`. Només fa servir enters: cap
    part depèn de la precisió decimal. Les parts de 0 cèntims no es retornen.
    """
    total_cents = sum(invested.values())
    if amount_cents <= 0 or total_cents <= 0:
        raise ValueError("amount_cents and the invested total must be positive")

    shares: dict[int, int] = {}
    remainders: dict[int, int] = {}
    for user_id, invested_cents in invested.items():
        shares[user_id], remainders[user_id] = divmod(
            amount_cents * invested_cents, total_cents
        )
    leftover_cents = amount_cents - sum(shares.values())
    # `sorted` és estable: en cas d'empat conserva l'ordre de `invested`.
    by_remainder = sorted(remainders, key=lambda user_id: -remainders[user_id])
    for user_id in by_remainder[:leftover_cents]:
        shares[user_id] += 1
    return {user_id: share for user_id, share in shares.items() if share > 0}


def distribute_funds(
    db: Session,
    *,
    user_id: int,
    opportunity_id: int,
    amount_cents: int,
    idempotency_key: UUID,
) -> DistributionResult:
    """Descompta l'import del saldo de l'entitat i l'abona als inversors.

    Dins la transacció de qui la crida: bloqueja l'oportunitat i després els
    wallets per `user_id` ascendent, el mateix ordre que `complete_acquisition`.
    Tota reserva o retirada bloqueja primer l'oportunitat, de manera que les
    inversions no poden canviar mentre es calcula el repartiment.

    Si la clau ja identifica un repartiment del mateix import en l'oportunitat,
    el retorna sense moure saldo ni tornar a notificar: dues peticions simultànies
    amb la mateixa clau s'esperen a l'oportunitat i la segona el troba fet.

    Cada inversor amb una part rep una notificació, excepte l'entitat que reparteix.

    El saldo ha de cobrir tot l'import, encara que una part torni a l'entitat.
    Llança `OpportunityNotFound`, `IdempotencyKeyReused`, `AcquisitionNotCompleted`
    o `InsufficientFunds` sense haver modificat res, i `WalletNotFound` si les
    dades són inconsistents perquè un inversor no té wallet.
    """
    opportunity = lock_own_opportunity(db, user_id=user_id, opportunity_id=opportunity_id)
    existing = db.scalar(
        select(Distribution).where(
            Distribution.opportunity_id == opportunity_id,
            Distribution.idempotency_key == idempotency_key,
        )
    )
    if existing is not None and existing.amount_cents != amount_cents:
        raise IdempotencyKeyReused("Idempotency key already used with another amount")
    if not accepts_distributions(opportunity):
        raise AcquisitionNotCompleted("Acquisition not completed")

    invested = invested_amounts(
        db.scalars(select(Commitment).where(Commitment.opportunity_id == opportunity_id))
    )
    if existing is not None:
        return replayed_result(db, existing, investors_count=len(invested))

    shares = split_proportionally(amount_cents, invested)
    wallets = {
        account_id: lock_wallet(db, account_id) for account_id in sorted({user_id, *shares})
    }
    promoter_wallet = wallets[user_id]
    # Un usuari sense wallet té saldo zero, igual que a la consulta del saldo.
    available_cents = promoter_wallet.available_cents if promoter_wallet else 0
    if promoter_wallet is None or amount_cents > available_cents:
        raise InsufficientFunds(amount_cents, available_cents)
    for account_id, wallet in wallets.items():
        if wallet is None:
            raise WalletNotFound(account_id)

    distribution = Distribution(
        opportunity_id=opportunity_id,
        user_id=user_id,
        amount_cents=amount_cents,
        idempotency_key=idempotency_key,
        # Posterior als bloquejos: l'ordre per data és el de confirmació, no el d'arribada.
        created_at=datetime.now(UTC),
    )
    db.add(distribution)
    db.flush()
    promoter_wallet.available_cents -= amount_cents
    for account_id, share_cents in shares.items():
        wallets[account_id].available_cents += share_cents
        db.add(
            DistributionShare(
                distribution_id=distribution.id, user_id=account_id, amount_cents=share_cents
            )
        )
        if account_id != user_id:
            db.add(Notification(user_id=account_id, distribution_id=distribution.id))
    db.flush()
    return DistributionResult(
        distribution=distribution,
        investors_count=len(invested),
        promoter_share_cents=shares.get(user_id, 0),
        wallet=promoter_wallet,
    )


def replayed_result(
    db: Session, distribution: Distribution, *, investors_count: int
) -> DistributionResult:
    """Resultat d'un repartiment ja fet, amb el saldo actual de l'entitat."""
    wallet = db.scalar(select(Wallet).where(Wallet.user_id == distribution.user_id))
    if wallet is None:
        raise WalletNotFound(distribution.user_id)
    share_cents = db.scalar(
        select(DistributionShare.amount_cents).where(
            DistributionShare.distribution_id == distribution.id,
            DistributionShare.user_id == distribution.user_id,
        )
    )
    return DistributionResult(
        distribution=distribution,
        investors_count=investors_count,
        promoter_share_cents=share_cents or 0,
        wallet=wallet,
    )
