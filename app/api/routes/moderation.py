"""Panell de moderació: rutes restringides als comptes moderadors."""
from collections import Counter
from datetime import UTC, datetime

from fastapi import APIRouter, Response, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.api.deps import CurrentModerator, DbSession
from app.api.queries.acquisitions import funded_acquisitions_statement
from app.api.routes.opportunities import read_opportunity_detail
from app.schemas.acquisition import AcquisitionRead, AcquisitionComplete, CompletedAcquisitionRead
from app.core.acquisitions import complete_acquisition, AcquisitionError
from app.core.commitments import OpportunityNotFound
from app.schemas.opportunity import RealEstateOpportunityDetailRead, BusinessOpportunityDetailRead
from app.core.moderation import ModerationActivity, activity_of, pending_activity
from app.models.opportunity import Opportunity
from app.schemas.moderation import ModerationActivityRead, ModerationSummaryRead

router = APIRouter(prefix="/api/moderation", tags=["moderation"])


@router.get("/summary", response_model=ModerationSummaryRead)
def get_moderation_summary(
    moderator: CurrentModerator,
    db: DbSession,
    response: Response,
) -> ModerationSummaryRead:
    """Resum del panell: recomptes per secció i activitats pendents de les tres.

    Cada oportunitat pendent surt una sola vegada, amb la seva categoria. Els
    recomptes són els de la llista, de manera que mai no es contradiuen.
    """
    response.headers["Cache-Control"] = "no-store"
    now = datetime.now(UTC)
    opportunities = db.scalars(
        select(Opportunity)
        .where(pending_activity(now))
        .order_by(Opportunity.updated_at.desc(), Opportunity.id.desc())
    ).all()
    activities = [
        ModerationActivityRead(
            opportunity_id=opportunity.id,
            title=opportunity.title,
            opportunity_type=opportunity.type,
            activity_type=activity,
        )
        for opportunity in opportunities
        # El filtre SQL i la classificació comparteixen definició; si mai divergissin,
        # l'oportunitat no es mostraria sense categoria.
        if (activity := activity_of(opportunity, now)) is not None
    ]
    counts = Counter(item.activity_type for item in activities)
    return ModerationSummaryRead(
        pending_review_count=counts[ModerationActivity.PENDING_REVIEW],
        pending_acquisitions_count=counts[ModerationActivity.PENDING_ACQUISITION],
        failed_campaigns_count=counts[ModerationActivity.FAILED_CAMPAIGN],
        activities=activities,
    )


@router.get("/acquisitions", response_model=list[AcquisitionRead])
def get_pending_acquisitions(
    moderator: CurrentModerator, db: DbSession, response: Response,
) -> list[AcquisitionRead]:
    """Llista completa de finançades pendents, immobiliàries i empresarials."""
    response.headers["Cache-Control"] = "no-store"
    return [AcquisitionRead.model_validate(row)
            for row in db.execute(funded_acquisitions_statement())]


@router.get(
    "/opportunities/{opportunity_id}",
    response_model=RealEstateOpportunityDetailRead | BusinessOpportunityDetailRead,
)
def get_moderation_opportunity(
    opportunity_id: int, moderator: CurrentModerator, db: DbSession, response: Response,
) -> RealEstateOpportunityDetailRead | BusinessOpportunityDetailRead:
    """Consulta la mateixa fitxa encara que l'oportunitat no sigui pública."""
    response.headers["Cache-Control"] = "no-store"
    return read_opportunity_detail(opportunity_id, db, include_non_public=True)


@router.post("/acquisitions/{opportunity_id}/complete", response_model=CompletedAcquisitionRead)
def confirm_external_acquisition(
    opportunity_id: int, body: AcquisitionComplete, moderator: CurrentModerator,
    db: DbSession, response: Response,
) -> CompletedAcquisitionRead:
    """Confirma l'operació externa i registra tots els canvis en un únic commit."""
    response.headers["Cache-Control"] = "no-store"
    try:
        opportunity, count = complete_acquisition(db, opportunity_id)
        result = CompletedAcquisitionRead(
            id=opportunity.id, title=opportunity.title, type=opportunity.type,
            target_amount_cents=opportunity.target_amount_cents,
            committed_cents=opportunity.committed_cents,
            acquisition_completed_at=opportunity.acquisition_completed_at,
            completed_commitments_count=count,
        )
        db.commit()
    except OpportunityNotFound:
        db.rollback()
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Opportunity not found") from None
    except AcquisitionError as error:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from None
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Acquisition completion conflict") from None
    except Exception:
        db.rollback()
        raise
    return result
