"""Tasques de moderació pendents: què compta a cada secció del panell.

És la definició compartida de les rutes de moderació. Cada oportunitat pendent
pertany a una sola categoria, i la categoria surt de l'estat de finançament
(`funding_status`), de manera que el panell i la resta de pantalles no es
contradiuen.

Les adquisicions amb `acquisition_completed_at` ja no són pendents. La #148
informarà aquest marcador dins de la transacció de compleció. Les campanyes
fallides continuen pendents fins que la US07.4 incorpori la seva resolució.
"""
from datetime import datetime
from enum import Enum

from sqlalchemy import ColumnElement, and_, exists, or_, select
from sqlalchemy.orm import Session

from app.core.funding import FundingStatus, funding_status
from app.models.opportunity import Opportunity, OpportunityStatus


class ModerationActivity(str, Enum):
    PENDING_REVIEW = "pending_review"
    PENDING_ACQUISITION = "pending_acquisition"
    FAILED_CAMPAIGN = "failed_campaign"


ACTIVITY_BY_FUNDING_STATUS = {
    FundingStatus.PENDING_REVIEW: ModerationActivity.PENDING_REVIEW,
    FundingStatus.FUNDED: ModerationActivity.PENDING_ACQUISITION,
    FundingStatus.EXPIRED: ModerationActivity.FAILED_CAMPAIGN,
}


def pending_review() -> ColumnElement[bool]:
    """Oportunitats que esperen la revisió d'un moderador, tinguin el termini que tinguin."""
    return Opportunity.status == OpportunityStatus.DRAFT


def pending_acquisition() -> ColumnElement[bool]:
    """Oportunitats publicades que han assolit l'objectiu i s'han de completar."""
    return and_(
        Opportunity.status == OpportunityStatus.PUBLISHED,
        Opportunity.committed_cents >= Opportunity.target_amount_cents,
        Opportunity.acquisition_completed_at.is_(None),
    )


def failed_campaign(now: datetime) -> ColumnElement[bool]:
    """Oportunitats publicades que han vençut sense assolir l'objectiu."""
    return and_(
        Opportunity.status == OpportunityStatus.PUBLISHED,
        Opportunity.committed_cents < Opportunity.target_amount_cents,
        Opportunity.deadline <= now,
    )


def pending_activity(now: datetime) -> ColumnElement[bool]:
    """Oportunitats amb alguna tasca de moderació pendent, de qualsevol categoria."""
    return or_(pending_review(), pending_acquisition(), failed_campaign(now))


def activity_of(opportunity: Opportunity, now: datetime) -> ModerationActivity | None:
    """Categoria de la tasca pendent de l'oportunitat; `None` si no en té cap."""
    if opportunity.acquisition_completed_at is not None:
        return None
    return ACTIVITY_BY_FUNDING_STATUS.get(funding_status(opportunity, now))


def has_pending_activities(db: Session, now: datetime) -> bool:
    return bool(db.scalar(select(exists().where(pending_activity(now)))))
