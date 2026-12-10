"""Comprometre saldo en una oportunitat en finançament, retirar-lo i consultar els compromisos propis."""
from datetime import UTC, datetime
from decimal import Decimal

from fastapi import APIRouter, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.orm import joinedload

from app.api.deps import CurrentUser, DbSession
from app.core.commitments import (
    BelowMinimumContribution,
    CommitmentAlreadyRetired,
    CommitmentError,
    CommitmentNotFound,
    CommitmentNotRetirable,
    InitialContributionNotRetirable,
    InsufficientFunds,
    OpportunityNotFound,
    ensure_in_funding,
    ensure_minimum_contribution,
    estimated_equity_percent,
    is_retirable,
    lock_opportunity,
    release_funds,
    reserve_funds,
)
from app.core.funding import FundingStatus, funding_status
from app.core.wallet import lock_wallet
from app.models.commitment import Commitment
from app.models.opportunity import Opportunity, OpportunityStatus, OpportunityType
from app.schemas.commitment import (
    CommitmentCreate,
    CommitmentOpportunityRead,
    CommitmentRead,
    CommitmentResultRead,
    OpportunityFundingRead,
    RetireCommitmentResultRead,
    RetiredCommitmentRead,
    UserCommitmentRead,
    UserCommitmentsRead,
    UserCommitmentsSummaryRead,
)
from app.schemas.wallet import BalanceRead

router = APIRouter(prefix="/api/opportunities", tags=["commitments"])
# Consultes de l'usuari autenticat sobre els seus propis compromisos.
me_router = APIRouter(prefix="/api/me/commitments", tags=["commitments"])

NOT_AVAILABLE = "Opportunity not available"
BELOW_MINIMUM = "Amount below the minimum contribution"
INSUFFICIENT_FUNDS = "Insufficient funds"
NOT_ACCEPTED = "Opportunity no longer accepts this contribution"
COMMITMENT_NOT_FOUND = "Commitment not found"
ALREADY_RETIRED = "Commitment already retired"
INITIAL_NOT_RETIRABLE = "Initial contribution cannot be retired"
NOT_RETIRABLE = "Commitment can no longer be retired"


def is_public(opportunity: Opportunity) -> bool:
    # El mateix criteri que el detall públic: no existeixen per a l'usuari els
    # esborranys, les rebutjades ni les que no tenen les dades del seu tipus.
    if opportunity.status not in (OpportunityStatus.PUBLISHED, OpportunityStatus.CLOSED):
        return False
    if opportunity.type == OpportunityType.REAL_ESTATE:
        return opportunity.real_estate is not None
    return opportunity.business is not None


def estimated_equity(opportunity: Opportunity, amount_cents: int) -> Decimal | None:
    """Participació estimada de la inversió; les aportacions immobiliàries no en tenen."""
    # Sense les dades empresarials no hi ha valoració prèvia amb què calcular-la.
    if opportunity.type != OpportunityType.EQUITY or opportunity.business is None:
        return None
    return estimated_equity_percent(
        amount_cents,
        pre_investment_valuation_cents=opportunity.business.pre_investment_valuation_cents,
        target_amount_cents=opportunity.target_amount_cents,
    )


def to_http_error(error: CommitmentError) -> HTTPException:
    if isinstance(error, OpportunityNotFound):
        return HTTPException(status.HTTP_404_NOT_FOUND, NOT_AVAILABLE)
    if isinstance(error, BelowMinimumContribution):
        return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, BELOW_MINIMUM)
    if isinstance(error, InsufficientFunds):
        return HTTPException(status.HTTP_409_CONFLICT, INSUFFICIENT_FUNDS)
    # Un compromís d'un altre usuari tampoc existeix: no se'n revela l'existència.
    if isinstance(error, CommitmentNotFound):
        return HTTPException(status.HTTP_404_NOT_FOUND, COMMITMENT_NOT_FOUND)
    if isinstance(error, CommitmentAlreadyRetired):
        return HTTPException(status.HTTP_409_CONFLICT, ALREADY_RETIRED)
    if isinstance(error, InitialContributionNotRetirable):
        return HTTPException(status.HTTP_409_CONFLICT, INITIAL_NOT_RETIRABLE)
    if isinstance(error, CommitmentNotRetirable):
        return HTTPException(status.HTTP_409_CONFLICT, NOT_RETIRABLE)
    # Ja no està en finançament o no li queda prou capital pendent.
    return HTTPException(status.HTTP_409_CONFLICT, NOT_ACCEPTED)


@router.post(
    "/{opportunity_id}/commitments",
    response_model=CommitmentResultRead,
    status_code=status.HTTP_201_CREATED,
)
def commit_contribution(
    opportunity_id: int,
    body: CommitmentCreate,
    current_user: CurrentUser,
    db: DbSession,
    response: Response,
) -> CommitmentResultRead:
    """Compromet una aportació o una inversió de l'usuari autenticat en una oportunitat.

    Serveix per a les oportunitats immobiliàries i les empresarials; en aquestes
    últimes la resposta inclou la participació estimada.

    Totes les comprovacions es fan amb l'oportunitat i el wallet bloquejats, de
    manera que el saldo i la disponibilitat es revaliden en el moment de confirmar.
    """
    response.headers["Cache-Control"] = "no-store"
    try:
        opportunity = lock_opportunity(db, opportunity_id)
        if not is_public(opportunity):
            raise OpportunityNotFound(opportunity_id)
        ensure_in_funding(opportunity, datetime.now(UTC))
        ensure_minimum_contribution(opportunity, body.amount_cents)
        commitment = reserve_funds(
            db,
            user_id=current_user.id,
            opportunity_id=opportunity_id,
            amount_cents=body.amount_cents,
        )
    except CommitmentError as error:
        # No s'ha modificat res; el rollback allibera els bloquejos.
        db.rollback()
        raise to_http_error(error) from None

    wallet = lock_wallet(db, current_user.id)
    result = CommitmentResultRead(
        commitment=CommitmentRead(
            id=commitment.id,
            opportunity_id=commitment.opportunity_id,
            amount_cents=commitment.amount_cents,
            created_at=commitment.created_at,
            estimated_equity=estimated_equity(opportunity, commitment.amount_cents),
        ),
        opportunity=OpportunityFundingRead.model_validate(opportunity),
        wallet=BalanceRead(
            available_cents=wallet.available_cents,
            committed_cents=wallet.committed_cents,
        ),
    )
    db.commit()
    return result


@router.post(
    "/{opportunity_id}/commitments/{commitment_id}/retire",
    response_model=RetireCommitmentResultRead,
)
def retire_commitment(
    opportunity_id: int,
    commitment_id: int,
    current_user: CurrentUser,
    db: DbSession,
    response: Response,
) -> RetireCommitmentResultRead:
    """Retira un compromís de l'usuari autenticat abans del tancament de l'oportunitat.

    L'import torna del saldo compromès al disponible i deixa de comptar al
    capital de l'oportunitat, tot en una sola transacció i amb l'oportunitat,
    el wallet i el compromís bloquejats. El compromís no s'esborra: queda
    marcat com a retirat.
    """
    response.headers["Cache-Control"] = "no-store"
    try:
        commitment, opportunity, wallet = release_funds(
            db,
            user_id=current_user.id,
            opportunity_id=opportunity_id,
            commitment_id=commitment_id,
        )
    except CommitmentError as error:
        # No s'ha modificat res; el rollback allibera els bloquejos.
        db.rollback()
        raise to_http_error(error) from None

    result = RetireCommitmentResultRead(
        commitment=RetiredCommitmentRead(
            id=commitment.id,
            opportunity_id=commitment.opportunity_id,
            amount_cents=commitment.amount_cents,
            created_at=commitment.created_at,
            estimated_equity=estimated_equity(opportunity, commitment.amount_cents),
            retired_at=commitment.retired_at,
        ),
        opportunity=OpportunityFundingRead.model_validate(opportunity),
        wallet=BalanceRead(
            available_cents=wallet.available_cents,
            committed_cents=wallet.committed_cents,
        ),
    )
    db.commit()
    return result


@me_router.get("", response_model=UserCommitmentsRead)
def get_my_commitments(
    current_user: CurrentUser,
    db: DbSession,
    response: Response,
) -> UserCommitmentsRead:
    """Compromisos de l'usuari autenticat, del més recent al més antic.

    Cada compromís es llista per separat, amb l'estat i el progrés que
    l'oportunitat té ara. Inclou les aportacions inicials a oportunitats pròpies
    pendents de revisió, que compten al total però no tenen detall públic. Els
    compromisos retirats ja no hi són. Les inversions completades es conserven
    a la llista, però no sumen al total reservat.
    """
    response.headers["Cache-Control"] = "no-store"
    rows = db.execute(
        select(Commitment, Opportunity)
        .join(Opportunity, Opportunity.id == Commitment.opportunity_id)
        .where(Commitment.user_id == current_user.id, Commitment.retired_at.is_(None))
        # Les dades de tipus decideixen si té detall públic i la participació estimada.
        .options(joinedload(Opportunity.real_estate), joinedload(Opportunity.business))
        .order_by(Commitment.created_at.desc(), Commitment.id.desc())
    ).all()

    now = datetime.now(UTC)
    commitments = [
        UserCommitmentRead(
            id=commitment.id,
            amount_cents=commitment.amount_cents,
            created_at=commitment.created_at,
            estimated_equity=estimated_equity(opportunity, commitment.amount_cents),
            can_retire=is_retirable(commitment, opportunity, now),
            completed_at=commitment.completed_at,
            opportunity=CommitmentOpportunityRead(
                id=opportunity.id,
                title=opportunity.title,
                type=opportunity.type,
                funding_status=funding_status(opportunity, now),
                target_amount_cents=opportunity.target_amount_cents,
                committed_cents=opportunity.committed_cents,
                deadline=opportunity.deadline,
                is_public=is_public(opportunity),
            ),
        )
        for commitment, opportunity in rows
    ]
    return UserCommitmentsRead(
        summary=UserCommitmentsSummaryRead(
            total_committed_cents=sum(item.amount_cents for item in commitments if item.completed_at is None),
            commitments_count=len(commitments),
            in_funding_count=sum(
                item.opportunity.funding_status == FundingStatus.IN_FUNDING
                for item in commitments
            ),
        ),
        commitments=commitments,
    )
