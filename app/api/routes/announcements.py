"""Novetats que una entitat promotora publica sobre les seves oportunitats."""
from fastapi import APIRouter, HTTPException, Response, status
from sqlalchemy import select

from app.api.deps import CurrentUser, DbSession
from app.api.routes.opportunities import PROMOTER_REQUIRED
from app.core.announcements import accepts_announcements, publish_announcement
from app.models.opportunity import Opportunity
from app.models.promoting_entity import PromotingEntity
from app.schemas.announcement import AnnouncementCreate, AnnouncementRead

router = APIRouter(prefix="/api/opportunities", tags=["announcements"])

OPPORTUNITY_NOT_FOUND = "Opportunity not found"
ANNOUNCEMENTS_NOT_ACCEPTED = "Opportunity does not accept announcements"


@router.post(
    "/{opportunity_id}/announcements",
    response_model=AnnouncementRead,
    status_code=status.HTTP_201_CREATED,
)
def publish_opportunity_announcement(
    opportunity_id: int,
    body: AnnouncementCreate,
    current_user: CurrentUser,
    db: DbSession,
    response: Response,
) -> AnnouncementRead:
    """Publica una novetat sobre una oportunitat de l'entitat promotora autenticada.

    Cada inversor actual de l'oportunitat en rep una notificació. La novetat i
    les notificacions es confirmen a la mateixa transacció, i l'oportunitat no
    es modifica.
    """
    response.headers["Cache-Control"] = "no-store"
    if db.get(PromotingEntity, current_user.id) is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, PROMOTER_REQUIRED)

    # Una oportunitat d'una altra entitat tampoc existeix: no se'n revela l'existència.
    opportunity = db.scalar(
        select(Opportunity).where(
            Opportunity.id == opportunity_id, Opportunity.user_id == current_user.id
        )
    )
    if opportunity is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, OPPORTUNITY_NOT_FOUND)
    if not accepts_announcements(opportunity):
        raise HTTPException(status.HTTP_409_CONFLICT, ANNOUNCEMENTS_NOT_ACCEPTED)

    try:
        announcement = publish_announcement(
            db, opportunity=opportunity, title=body.title, message=body.message
        )
        result = AnnouncementRead.model_validate(announcement)
        db.commit()
    except Exception:
        # Ni la novetat ni cap notificació parcial queden desades.
        db.rollback()
        raise
    return result
