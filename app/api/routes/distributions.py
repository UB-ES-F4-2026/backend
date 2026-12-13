"""Repartir fons entre els inversors d'una oportunitat pròpia i consultar-ne els repartiments."""
from fastapi import APIRouter, HTTPException, Response, status
from fastapi.responses import JSONResponse

from app.api.deps import CurrentUser, DbSession
from app.api.routes.opportunities import (
    INSUFFICIENT_BALANCE,
    OPPORTUNITY_NOT_FOUND,
    ensure_promoter,
)
from app.core.commitments import InsufficientFunds, OpportunityNotFound
from app.core.distributions import (
    AcquisitionNotCompleted,
    IdempotencyKeyReused,
    distribute_funds,
    opportunity_distributions,
)
from app.models.distribution import Distribution
from app.models.opportunity import Opportunity
from app.schemas.distribution import (
    DistributionConflictCode,
    DistributionConflictRead,
    DistributionCreate,
    DistributionRead,
    DistributionResultRead,
)
from app.schemas.wallet import BalanceRead

router = APIRouter(prefix="/api/opportunities", tags=["distributions"])
# Consultes de l'entitat promotora sobre els repartiments de les seves oportunitats (US08.2).
me_router = APIRouter(prefix="/api/me/opportunities", tags=["distributions"])

NO_STORE = {"Cache-Control": "no-store"}


def conflict(code: DistributionConflictCode, detail: str) -> JSONResponse:
    """409 amb `detail` textual, com la resta de l'API, i un codi que el distingeix."""
    body = DistributionConflictRead(detail=detail, code=code)
    return JSONResponse(
        body.model_dump(mode="json"), status.HTTP_409_CONFLICT, headers=NO_STORE
    )


@router.post(
    "/{opportunity_id}/distributions",
    response_model=DistributionResultRead,
    status_code=status.HTTP_201_CREATED,
    responses={status.HTTP_409_CONFLICT: {"model": DistributionConflictRead}},
)
def create_distribution(
    opportunity_id: int,
    body: DistributionCreate,
    current_user: CurrentUser,
    db: DbSession,
    response: Response,
) -> DistributionResultRead | JSONResponse:
    """Reparteix un import entre els inversors d'una oportunitat pròpia (US08.1).

    L'adquisició ha d'estar completada. En una sola transacció, l'import surt del
    saldo disponible de l'entitat i s'abona als inversors en proporció al que hi
    ha invertit cadascun. Repetir la petició amb la mateixa `idempotency_key` i el
    mateix import retorna el repartiment ja fet, amb el mateix 201.
    """
    response.headers.update(NO_STORE)
    ensure_promoter(db, current_user.id)
    try:
        result = distribute_funds(
            db,
            user_id=current_user.id,
            opportunity_id=opportunity_id,
            amount_cents=body.amount_cents,
            idempotency_key=body.idempotency_key,
        )
        read = DistributionResultRead(
            distribution=DistributionRead.model_validate(result.distribution),
            investors_count=result.investors_count,
            promoter_share_cents=result.promoter_share_cents,
            wallet=BalanceRead(
                available_cents=result.wallet.available_cents,
                committed_cents=result.wallet.committed_cents,
            ),
        )
        db.commit()
    except OpportunityNotFound:
        db.rollback()
        raise HTTPException(status.HTTP_404_NOT_FOUND, OPPORTUNITY_NOT_FOUND) from None
    except AcquisitionNotCompleted as error:
        db.rollback()
        return conflict(DistributionConflictCode.ACQUISITION_NOT_COMPLETED, str(error))
    except InsufficientFunds:
        db.rollback()
        return conflict(DistributionConflictCode.INSUFFICIENT_BALANCE, INSUFFICIENT_BALANCE)
    except IdempotencyKeyReused as error:
        db.rollback()
        return conflict(DistributionConflictCode.IDEMPOTENCY_KEY_REUSED, str(error))
    except Exception:
        db.rollback()
        raise
    return read


@me_router.get("/{opportunity_id}/distributions", response_model=list[DistributionRead])
def list_distributions(
    opportunity_id: int,
    current_user: CurrentUser,
    db: DbSession,
    response: Response,
) -> list[Distribution]:
    """Repartiments d'una oportunitat pròpia, del més recent al més antic (US08.2).

    De cada un, només l'import total i la data: cap part ni identitat dels
    inversors. Sense repartiments, la llista és buida. La d'una altra entitat no
    existeix per a qui consulta.
    """
    response.headers.update(NO_STORE)
    ensure_promoter(db, current_user.id)
    opportunity = db.get(Opportunity, opportunity_id)
    if opportunity is None or opportunity.user_id != current_user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, OPPORTUNITY_NOT_FOUND)
    return opportunity_distributions(db, opportunity_id)
