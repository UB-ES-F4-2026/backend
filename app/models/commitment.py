"""Compromisos: imports que un usuari reserva del seu saldo per a una oportunitat."""
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class Commitment(Base):
    """Un compromís reserva saldo; no és un cobrament ni una compra de participacions.

    Un usuari pot tenir diversos compromisos sobre la mateixa oportunitat: cada
    aportació es registra per separat. Són registres financers, de manera que
    no s'esborren en cascada amb l'usuari ni amb l'oportunitat. Tampoc quan es
    retiren: la retirada es registra a `retired_at` i el compromís deixa de
    comptar al saldo, al capital de l'oportunitat i a «Mis inversiones».
    En completar l'adquisició, completed_at registra la inversió completada:
    deixa de reservar saldo però es conserva a l'historial de l'usuari.
    """

    __tablename__ = "commitments"
    __table_args__ = (
        CheckConstraint("amount_cents > 0", name="amount_cents_positive"),
        CheckConstraint("retired_at IS NULL OR completed_at IS NULL", name="retired_or_completed"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), index=True
    )
    opportunity_id: Mapped[int] = mapped_column(
        ForeignKey("opportunities.id", ondelete="RESTRICT"), index=True
    )
    amount_cents: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # Aportació inicial de l'entitat promotora en crear l'oportunitat: no es pot retirar.
    is_initial: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false"
    )
    # Moment de retirada; una compleció es registra separadament a completed_at.
    retired_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # Inversió completada: es conserva l'historial però ja no reserva saldo.
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
