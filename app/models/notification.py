"""Notificacions: els avisos de novetats i de repartiments que rep cada inversor."""
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class Notification(Base):
    """Un destinatari d'una novetat o d'un repartiment, amb el seu estat de lectura.

    Cada notificació és d'una sola cosa: té `announcement_id` o `distribution_id`,
    mai tots dos. Hi ha com a màxim una notificació per usuari i novetat o
    repartiment, encara que l'usuari hagi fet diverses aportacions a l'oportunitat.
    Les restriccions d'unicitat comencen per `user_id`, de manera que el seu índex
    també serveix per filtrar les notificacions d'un usuari. L'import rebut no es
    copia: és el de la `DistributionShare` de l'usuari.
    """

    __tablename__ = "notifications"
    __table_args__ = (
        UniqueConstraint(
            "user_id", "announcement_id", name="uq_notifications_user_id_announcement_id"
        ),
        UniqueConstraint(
            "user_id", "distribution_id", name="uq_notifications_user_id_distribution_id"
        ),
        CheckConstraint(
            "num_nonnulls(announcement_id, distribution_id) = 1", name="single_source"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    announcement_id: Mapped[int | None] = mapped_column(
        ForeignKey("opportunity_announcements.id", ondelete="CASCADE"), index=True
    )
    distribution_id: Mapped[int | None] = mapped_column(
        ForeignKey("distributions.id", ondelete="CASCADE"), index=True
    )
    # Moment de la primera lectura; nul mentre la notificació no s'ha llegit.
    read_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
