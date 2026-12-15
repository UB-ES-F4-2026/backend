"""Repartiments de fons d'una oportunitat entre els seus inversors (US08.1)."""
from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class Distribution(Base):
    """Un import que l'entitat promotora ha repartit entre els inversors.

    És un registre financer: no s'esborra en cascada amb l'oportunitat ni amb
    l'usuari. La suma de les seves `DistributionShare` és sempre `amount_cents`.
    """

    __tablename__ = "distributions"
    __table_args__ = (
        CheckConstraint("amount_cents > 0", name="amount_cents_positive"),
        # Repetir una petició amb la mateixa clau no pot crear un segon repartiment.
        UniqueConstraint("opportunity_id", "idempotency_key"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    opportunity_id: Mapped[int] = mapped_column(
        ForeignKey("opportunities.id", ondelete="RESTRICT"), index=True
    )
    # Compte que fa el repartiment i de qui surt l'import.
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), index=True
    )
    amount_cents: Mapped[int] = mapped_column(BigInteger)
    # La genera el client, una per a cada repartiment que vol fer.
    idempotency_key: Mapped[UUID] = mapped_column(Uuid)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class DistributionShare(Base):
    """Part d'un repartiment abonada a un inversor; les de 0 cèntims no es desen."""

    __tablename__ = "distribution_shares"
    __table_args__ = (
        CheckConstraint("amount_cents > 0", name="amount_cents_positive"),
        UniqueConstraint("distribution_id", "user_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    distribution_id: Mapped[int] = mapped_column(
        ForeignKey("distributions.id", ondelete="RESTRICT"), index=True
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), index=True
    )
    amount_cents: Mapped[int] = mapped_column(BigInteger)
