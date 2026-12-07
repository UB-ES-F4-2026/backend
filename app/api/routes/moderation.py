"""Panell de moderació: rutes restringides als comptes moderadors."""
from collections import Counter
from datetime import UTC, datetime

from fastapi import APIRouter, Response
from sqlalchemy import select

from app.api.deps import CurrentModerator, DbSession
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
