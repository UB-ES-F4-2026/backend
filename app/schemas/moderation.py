"""Respostes del panell de moderació."""
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.core.moderation import ModerationActivity
from app.core.opportunity_review import ReviewConflictCode
from app.models.opportunity import OpportunityStatus, OpportunityType
from app.schemas.opportunity import (
    BusinessOpportunityDetailRead,
    RealEstateOpportunityDetailRead,
)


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


# --- Revisió d'oportunitats (US07.1) ---------------------------------------------


class PendingReviewRead(BaseModel):
    """Una fila de «Pendientes de revisión».

    `version` és la que s'envia en aprovar o rebutjar des de la llista.
    """

    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    type: OpportunityType
    promoter_legal_name: str
    version: int


class ModerationRealEstateOpportunityDetailRead(RealEstateOpportunityDetailRead):
    """La fitxa pública amb la versió que es consulta, per decidir-hi a sobre."""

    version: int


class ModerationBusinessOpportunityDetailRead(BusinessOpportunityDetailRead):
    """La fitxa pública amb la versió que es consulta, per decidir-hi a sobre."""

    version: int


class ReviewDecisionCreate(BaseModel):
    """La versió de l'oportunitat sobre la qual decideix el moderador."""

    model_config = ConfigDict(extra="forbid")

    version: StrictInt = Field(ge=1)


class ReviewDecisionRead(BaseModel):
    """L'oportunitat tal com queda després de la decisió."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    type: OpportunityType
    status: OpportunityStatus
    date_published: datetime | None
    reviewed_at: datetime


class ReviewConflictRead(BaseModel):
    detail: str
    # Distingeix els conflictes sense dependre del text de `detail`, com a la US08.1.
    code: ReviewConflictCode
