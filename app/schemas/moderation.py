"""Respostes del panell de moderació."""
from pydantic import BaseModel

from app.core.moderation import ModerationActivity
from app.models.opportunity import OpportunityType


class ModerationActivityRead(BaseModel):
    """Una oportunitat que requereix la intervenció d'un moderador."""

    opportunity_id: int
    title: str
    opportunity_type: OpportunityType
    activity_type: ModerationActivity


class ModerationSummaryRead(BaseModel):
    """Recomptes de cada secció del panell i la llista unificada d'activitats pendents.

    Sense tasques pendents els tres recomptes són 0 i la llista és buida.
    """

    pending_review_count: int
    pending_acquisitions_count: int
    failed_campaigns_count: int
    # Les tres categories barrejades, de la modificada més recentment a la més antiga.
    activities: list[ModerationActivityRead]
