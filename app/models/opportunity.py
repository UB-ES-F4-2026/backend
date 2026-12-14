"""Investment opportunities offered by the platform."""
from datetime import datetime
from enum import Enum
from typing import TYPE_CHECKING

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Enum as SqlEnum,
    ForeignKey,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.business_opportunity import BusinessOpportunity
from app.models.promoting_entity import PromotingEntity
from app.models.real_estate_opportunity import RealEstateOpportunity

if TYPE_CHECKING:
    from app.models.opportunity_image import OpportunityImage


class OpportunityType(str, Enum):
    REAL_ESTATE = "real_estate"
    EQUITY = "equity"


class OpportunityStatus(str, Enum):
    DRAFT = "draft"
    PUBLISHED = "published"
    REJECTED = "rejected"
    CLOSED = "closed"
    # L'entitat l'ha cancel·lada abans de rebre fons d'altres inversors (US06.2).
    CANCELLED = "cancelled"


class Opportunity(Base):
    __tablename__ = "opportunities"
    __table_args__ = (
        # El porcentaje de financiación divide por el objetivo: no puede ser cero.
        CheckConstraint("target_amount_cents > 0", name="target_amount_positive"),
        CheckConstraint("committed_cents >= 0", name="committed_amount_non_negative"),
        CheckConstraint(
            "minimum_contribution_cents > 0", name="minimum_contribution_positive"
        ),
        # Solo published y closed son públicas, y requieren fecha de publicación.
        CheckConstraint(
            "status NOT IN ('published', 'closed') OR date_published IS NOT NULL",
            name="public_status_requires_date_published",
        ),
        # closed es un cierre anticipado: date_closed guarda cuándo se produjo.
        CheckConstraint(
            "(status = 'closed') = (date_closed IS NOT NULL)",
            name="closed_status_matches_date_closed",
        ),
        CheckConstraint("version >= 1", name="version_positive"),
        # Qui ha decidit la revisió, sempre amb la data; la data es conserva si el
        # compte del moderador s'esborra.
        CheckConstraint(
            "reviewed_by_id IS NULL OR reviewed_at IS NOT NULL",
            name="reviewer_requires_reviewed_at",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # Toda oportunidad pertenece a una entidad promotora (su clave es el id del usuario).
    user_id: Mapped[int] = mapped_column(
        ForeignKey("promoting_entities.user_id", ondelete="CASCADE"), index=True
    )
    type: Mapped[OpportunityType] = mapped_column(
        SqlEnum(
            OpportunityType,
            name="opportunity_type",
            native_enum=True,
            values_callable=lambda enum: [member.value for member in enum],
        )
    )
    status: Mapped[OpportunityStatus] = mapped_column(
        SqlEnum(
            OpportunityStatus,
            name="opportunity_status",
            native_enum=True,
            values_callable=lambda enum: [member.value for member in enum],
        ),
        default=OpportunityStatus.PUBLISHED,  # Canviar quan afegim el rol de verificador
        server_default=OpportunityStatus.PUBLISHED.value,
    )
    title: Mapped[str] = mapped_column(String(255))
    description: Mapped[str] = mapped_column(Text)
    location: Mapped[str] = mapped_column(String(255))
    cover_image_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    # Imports en BigInteger: un enter de 32 bits no passa de 21.474.836,47 €.
    target_amount_cents: Mapped[int] = mapped_column(BigInteger)
    committed_cents: Mapped[int] = mapped_column(BigInteger, default=0)
    # Nulable: los registros existentes no la tienen y no se inventan valores.
    minimum_contribution_cents: Mapped[int | None] = mapped_column(BigInteger)
    deadline: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    date_published: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    date_closed: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # La #148 informarà aquesta data dins de la transacció de compleció.
    acquisition_completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Versió de la proposta (US07.1): augmenta amb cada edició del promotor que canvia
    # alguna cosa. El moderador decideix sobre la versió que ha consultat.
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    # Decisió de la revisió (US07.1): moderador i moment en què s'ha aprovat o rebutjat.
    reviewed_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    promoter: Mapped[PromotingEntity] = relationship()
    # Datos específicos de la categoría inmobiliaria, si los tiene.
    real_estate: Mapped[RealEstateOpportunity | None] = relationship(
        back_populates="opportunity", cascade="all, delete-orphan", passive_deletes=True
    )
    images: Mapped[list["OpportunityImage"]] = relationship(
        back_populates="opportunity",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="OpportunityImage.position",
    )
    business: Mapped[BusinessOpportunity | None] = relationship(
        back_populates="opportunity", cascade="all, delete-orphan", passive_deletes=True
    )
