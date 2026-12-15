"""Base comuna per comprometre saldo en una oportunitat.

Les rutes que comprometen una aportació o una inversió, i la creació d'una
oportunitat amb aportació inicial, fan servir `reserve_funds`; la retirada d'un
compromís fa el camí invers amb `release_funds`, i la cancel·lació d'una
oportunitat retira tots els de l'entitat amb `retire_commitments_by_user`. Cap funció
d'aquest mòdul fa `commit()`: la transacció és de qui les crida, que també
tradueix les excepcions a la resposta HTTP que li correspongui.
"""
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.funding import FundingStatus, funding_status
from app.core.wallet import lock_wallet
from app.models.commitment import Commitment
from app.models.opportunity import Opportunity
from app.models.wallet import Wallet


class CommitmentError(Exception):
    """Una reserva no s'ha pogut fer; no s'ha modificat cap dada."""


class OpportunityNotFound(CommitmentError):
    def __init__(self, opportunity_id: int) -> None:
        super().__init__(f"Opportunity {opportunity_id} not found")
        self.opportunity_id = opportunity_id


class ExceedsRemainingCapital(CommitmentError):
    def __init__(self, amount_cents: int, remaining_cents: int) -> None:
        super().__init__("Amount exceeds the remaining capital of the opportunity")
        self.amount_cents = amount_cents
        self.remaining_cents = remaining_cents


class InsufficientFunds(CommitmentError):
    def __init__(self, amount_cents: int, available_cents: int) -> None:
        super().__init__("Insufficient available balance")
        self.amount_cents = amount_cents
        self.available_cents = available_cents


class OpportunityNotFundable(CommitmentError):
    def __init__(self, opportunity_id: int) -> None:
        super().__init__(f"Opportunity {opportunity_id} is not in funding")
        self.opportunity_id = opportunity_id


class BelowMinimumContribution(CommitmentError):
    def __init__(self, amount_cents: int, minimum_cents: int) -> None:
        super().__init__("Amount below the minimum contribution")
        self.amount_cents = amount_cents
        self.minimum_cents = minimum_cents


class CommitmentNotFound(CommitmentError):
    def __init__(self, commitment_id: int) -> None:
        super().__init__(f"Commitment {commitment_id} not found")
        self.commitment_id = commitment_id


class CommitmentAlreadyRetired(CommitmentError):
    def __init__(self, commitment_id: int) -> None:
        super().__init__(f"Commitment {commitment_id} is already retired")
        self.commitment_id = commitment_id


class InitialContributionNotRetirable(CommitmentError):
    def __init__(self, commitment_id: int) -> None:
        super().__init__(f"Commitment {commitment_id} is the promoter's initial contribution")
        self.commitment_id = commitment_id


class WalletNotFound(CommitmentError):
    """L'usuari té compromisos vigents però no té wallet: les dades són inconsistents."""

    def __init__(self, user_id: int) -> None:
        super().__init__(f"User {user_id} has active commitments but no wallet")
        self.user_id = user_id


class CommitmentNotRetirable(CommitmentError):
    def __init__(self, commitment_id: int, status: FundingStatus) -> None:
        super().__init__(f"Commitment {commitment_id} can no longer be retired ({status.value})")
        self.commitment_id = commitment_id
        self.status = status


def ensure_in_funding(opportunity: Opportunity, now: datetime) -> None:
    """Comprova que l'oportunitat admet aportacions dels usuaris en aquest moment.

    Està en finançament (`FundingStatus.IN_FUNDING`) si és publicada, no s'ha
    tancat, no ha vençut i encara no ha assolit l'objectiu: les mateixes
    condicions que el catàleg disponible (`available_opportunity_filter`).
    Cal cridar-la sobre l'oportunitat que retorna `lock_opportunity`.
    """
    if funding_status(opportunity, now) != FundingStatus.IN_FUNDING:
        raise OpportunityNotFundable(opportunity.id)


def ensure_minimum_contribution(opportunity: Opportunity, amount_cents: int) -> None:
    """Comprova l'aportació mínima; les oportunitats que no en tenen admeten qualsevol import.

    Quan el capital pendent ja és inferior a l'aportació mínima, el mínim passa
    a ser el pendent: l'única aportació possible és exactament la que completa
    l'objectiu. Cal cridar-la sobre l'oportunitat que retorna `lock_opportunity`.
    """
    minimum_cents = opportunity.minimum_contribution_cents
    if minimum_cents is None:
        return
    remaining_cents = opportunity.target_amount_cents - opportunity.committed_cents
    required_cents = min(minimum_cents, remaining_cents)
    if amount_cents < required_cents:
        raise BelowMinimumContribution(amount_cents, required_cents)


def ensure_retirable(commitment: Commitment, opportunity: Opportunity, now: datetime) -> None:
    """Comprova que l'usuari pot retirar el compromís en aquest moment.

    Només es pot retirar mentre l'oportunitat està en finançament: publicada,
    sense tancament anticipat, abans del termini i sense haver assolit
    l'objectiu. L'aportació inicial de l'entitat promotora no es pot retirar
    mai, i un compromís ja retirat no es retira dues vegades. Per decidir-ho
    amb dades fiables, cal cridar-la sobre l'oportunitat que retorna
    `lock_opportunity` i el compromís bloquejat.
    """
    if commitment.retired_at is not None:
        raise CommitmentAlreadyRetired(commitment.id)
    if commitment.is_initial:
        raise InitialContributionNotRetirable(commitment.id)
    status = funding_status(opportunity, now)
    if commitment.completed_at is not None or status != FundingStatus.IN_FUNDING:
        raise CommitmentNotRetirable(commitment.id, status)


def is_retirable(commitment: Commitment, opportunity: Opportunity, now: datetime) -> bool:
    """Indicador de «Mis inversiones»: el mateix criteri que `ensure_retirable`."""
    try:
        ensure_retirable(commitment, opportunity, now)
    except CommitmentError:
        return False
    return True


def estimated_equity_percent(
    amount_cents: int, *, pre_investment_valuation_cents: int, target_amount_cents: int
) -> Decimal:
    """Participació estimada, en percentatge, d'una inversió en una oportunitat empresarial.

    És la part de l'empresa que correspondria a l'import si s'assoleix l'objectiu:
    import / (valoració prèvia + objectiu). No s'arrodoneix, igual que
    `equity_offered` al detall: l'arrodoniment és cosa de la presentació.
    """
    post_investment_valuation_cents = pre_investment_valuation_cents + target_amount_cents
    return Decimal(amount_cents) / Decimal(post_investment_valuation_cents) * Decimal(100)


def lock_opportunity(db: Session, opportunity_id: int) -> Opportunity:
    """Bloqueja l'oportunitat fins que acabi la transacció actual.

    Qui hagi de comprovar l'estat o el termini abans de reservar ho fa sobre
    l'oportunitat que retorna aquesta funció, dins la mateixa transacció que
    `reserve_funds`: així ningú la pot canviar entre la comprovació i la reserva.
    """
    opportunity = db.scalar(
        select(Opportunity)
        .where(Opportunity.id == opportunity_id)
        .with_for_update(of=Opportunity)
        # Descarta l'estat que la sessió pogués tenir llegit abans del bloqueig.
        .execution_options(populate_existing=True)
    )
    if opportunity is None:
        raise OpportunityNotFound(opportunity_id)
    return opportunity


def reserve_funds(
    db: Session,
    *,
    user_id: int,
    opportunity_id: int,
    amount_cents: int,
    is_initial: bool = False,
) -> Commitment:
    """Traspassa `amount_cents` del saldo disponible al compromès i el registra.

    Dins la transacció de qui la crida: bloqueja l'oportunitat i després el
    wallet, valida l'import contra el capital pendent i el saldo disponible,
    i actualitza compromís, saldo i capital compromès de l'oportunitat. Si qui
    la crida no fa `commit()`, no queda cap dels tres canvis.

    Només valida el que és cert per a qualsevol reserva. L'estat, el termini,
    l'import mínim i el tipus d'oportunitat són responsabilitat de qui la crida.
    Una oportunitat creada a la mateixa transacció ha d'haver passat per
    `flush()` abans. `is_initial` marca l'aportació inicial de l'entitat
    promotora, que després no es podrà retirar.

    Llança `OpportunityNotFound`, `ExceedsRemainingCapital` o
    `InsufficientFunds` sense haver modificat res. Els bloquejos es mantenen
    fins que qui la crida fa `rollback()` o `commit()`.
    """
    if amount_cents <= 0:
        raise ValueError("amount_cents must be positive")

    opportunity = lock_opportunity(db, opportunity_id)
    wallet = lock_wallet(db, user_id)

    remaining_cents = opportunity.target_amount_cents - opportunity.committed_cents
    if amount_cents > remaining_cents:
        raise ExceedsRemainingCapital(amount_cents, max(remaining_cents, 0))
    # Un usuari sense wallet té saldo zero, igual que a la consulta del saldo.
    available_cents = wallet.available_cents if wallet else 0
    if amount_cents > available_cents:
        raise InsufficientFunds(amount_cents, available_cents)

    wallet.available_cents -= amount_cents
    wallet.committed_cents += amount_cents
    opportunity.committed_cents += amount_cents
    commitment = Commitment(
        user_id=user_id,
        opportunity_id=opportunity_id,
        amount_cents=amount_cents,
        is_initial=is_initial,
    )
    db.add(commitment)
    db.flush()
    return commitment


def retire_commitments_by_user(
    db: Session, *, user_id: int, opportunity: Opportunity, now: datetime
) -> list[Commitment]:
    """Retira tots els compromisos vigents de l'usuari a l'oportunitat i n'abona l'import.

    Dins la transacció de qui la crida, amb l'oportunitat ja bloquejada per
    `lock_opportunity`: bloqueja el wallet i després els compromisos, el mateix
    ordre que `reserve_funds` i `release_funds`. Inclou l'aportació inicial i no
    comprova si l'oportunitat està en finançament: qui la crida decideix si la
    retirada és vàlida. Els compromisos ja retirats no es tornen a abonar, ni
    els completats (US07.2), que ja no reserven saldo.
    Retorna els compromisos retirats; cap si l'usuari no en tenia. Si en té
    però no té wallet, llança `WalletNotFound` sense haver modificat res.
    """
    wallet = lock_wallet(db, user_id)
    commitments = list(
        db.scalars(
            select(Commitment)
            .where(
                Commitment.user_id == user_id,
                Commitment.opportunity_id == opportunity.id,
                Commitment.retired_at.is_(None),
                # Una inversió completada ja no reserva saldo: no hi ha res a retornar.
                Commitment.completed_at.is_(None),
            )
            .order_by(Commitment.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    if not commitments:
        return []
    # Tot compromís en descompta saldo: sense wallet, l'import no es pot retornar.
    if wallet is None:
        raise WalletNotFound(user_id)

    released_cents = sum(commitment.amount_cents for commitment in commitments)
    wallet.committed_cents -= released_cents
    wallet.available_cents += released_cents
    opportunity.committed_cents -= released_cents
    for commitment in commitments:
        commitment.retired_at = now
    db.flush()
    return commitments


def release_funds(
    db: Session, *, user_id: int, opportunity_id: int, commitment_id: int
) -> tuple[Commitment, Opportunity, Wallet]:
    """Retira un compromís de l'usuari: torna l'import del saldo compromès al disponible.

    Dins la transacció de qui la crida: bloqueja l'oportunitat, el wallet i el
    compromís, en aquest ordre (el mateix que `reserve_funds`, perquè una
    reserva i una retirada simultànies no s'esperin entre si). Valida la
    retirada amb `ensure_retirable` i actualitza compromís, saldo i capital
    compromès de l'oportunitat. Si qui la crida no fa `commit()`, no queda cap
    dels tres canvis. Obté el moment actual amb `datetime.now(UTC)`, després de
    bloquejar les entitats, per assegurar que no es produeix cap cas extrem de 
    canvi d'estat entre la comprovació i la retirada.

    Un compromís d'un altre usuari o d'una altra oportunitat no existeix per a
    qui la crida: llança `CommitmentNotFound`, igual que si no existís. Dues
    retirades simultànies del mateix compromís s'esperen a l'oportunitat, i la
    segona el troba ja retirat (`CommitmentAlreadyRetired`): l'import no es
    torna a abonar. Llança les excepcions sense haver modificat res.
    """
    opportunity = lock_opportunity(db, opportunity_id)
    wallet = lock_wallet(db, user_id)
    commitment = db.scalar(
        select(Commitment)
        .where(
            Commitment.id == commitment_id,
            Commitment.opportunity_id == opportunity_id,
            Commitment.user_id == user_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    # Sense wallet no hi pot haver cap compromís seu: tot compromís en descompta saldo.
    if commitment is None or wallet is None:
        raise CommitmentNotFound(commitment_id)

    now = datetime.now(UTC)
    ensure_retirable(commitment, opportunity, now)

    wallet.committed_cents -= commitment.amount_cents
    wallet.available_cents += commitment.amount_cents
    opportunity.committed_cents -= commitment.amount_cents
    commitment.retired_at = now
    db.flush()
    return commitment, opportunity, wallet
